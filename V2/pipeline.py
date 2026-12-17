"""Coordinator + per-case scraping logic."""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from . import parsers, pdf as pdfmod
from .captcha import CaptchaSolver
from .config import CASE_HEARINGS, CAPTURE_SECTIONS, COMPLETE, CUSTOM_PREFIX, FINAL_JUDGMENTS, Config, Location, SearchSpec, capture_scope
from .http import (BadContent, EcourtsError, EcourtsSession, HandshakeError, HttpFailure, RequestsTransport,
                   SessionInvalid)
from .ratelimit import AutoTune, BlockedAbort, BlockGuard, ConcurrencyGate, Governor, Metrics, RateLimiter
from .search import run_search
from .store import Store, now

log = logging.getLogger("V2.pipeline")


def ordered_case_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep the first usable row for each CNR in portal result order."""
    cases = {}
    for row in rows:
        cnr = row.get("cnr")
        if cnr and row.get("view_params"):
            cases.setdefault(cnr, row)
    return list(cases.values())


def vb_body(args: List[str], loc: Location) -> Dict[str, str]:
    """Body of home/viewBusiness exactly as the site's viewBusiness() builds it."""
    a = dict(zip(parsers.VB_ARG_NAMES, args))
    body = {"court_code": a["court_code"], "state_code": a["state_code"], "dist_code": a["dist_code"]}
    if a.get("search_by") != "cnr":
        body["court_complex_code"] = loc.complex_code
    body.update({"nextdate1": a["nextdate1"], "case_number1": a["case_number1"], "disposal_flag": a["disposal_flag"],
                 "businessDate": a["businessDate"], "national_court_code": a["national_court_code"],
                 "court_no": a["court_no"], "search_by": a["search_by"], "srno": a["srno"]})
    return body


def pdf_body(args: List[str]) -> Dict[str, str]:
    a = dict(zip(parsers.PDF_ARG_NAMES, args))
    return {"normal_v": a["normal_v"], "case_val": a["case_val"], "court_code": a["court_code"],
            "filename": a["filename"], "appFlag": a["appFlag"]}


def ia_body(args: List[str], loc: Location) -> Dict[str, str]:
    """Body of home/viewIABusiness exactly as the site's viewIABusiness() builds it."""
    a = dict(zip(parsers.IA_ARG_NAMES, args))
    body = {"state_code": loc.state_code, "dist_code": loc.dist_code}
    if a.get("search_by") != "cnr":
        body["court_complex_code"] = loc.complex_code
    for k in parsers.IA_ARG_NAMES:
        body[k] = a[k]
    return body


class CaseScraper:
    """Fetches everything about ONE case using ONE session (sequential: the token rotates)."""

    MAX_CONSEC_FAIL = 3

    def __init__(self, session: EcourtsSession, cfg: Config, loc: Location, pdf_dir: Optional[str],
                 linked_seen: Optional[set] = None, linked_lock: Optional[threading.Lock] = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.s, self.cfg, self.loc, self.pdf_dir = session, cfg, loc, pdf_dir
        self.linked_seen = linked_seen if linked_seen is not None else set()
        self.linked_lock = linked_lock or threading.Lock()
        self._sleep = sleep

    # -- helpers
    def _call(self, endpoint: str, params: Dict[str, Any], raw: List[Dict[str, Any]], cnr: str,
              key: str) -> Dict[str, Any]:
        j = self.s.post_ajax(endpoint, params)
        if self.cfg.store_raw and (self.cfg.scrape_mode == COMPLETE or endpoint != "home/viewHistory"):
            body = json.dumps({k: v for k, v in j.items() if k != "app_token"}, ensure_ascii=False)
            raw.append({"endpoint": endpoint.split("&")[0], "params": params, "status": j.get("status"),
                        "body": body, "ts": now()})
        if key not in j or j.get(key) in (None, ""):
            raise EcourtsError(f"{endpoint}: response has no {key!r}: {str(j)[:200]}")
        return j

    def _retry(self, fn: Callable[[], Any], tries: int = 3) -> Any:
        last: Optional[Exception] = None
        for n in range(1, tries + 1):
            try:
                return fn()
            except EcourtsError as e:     # (BlockedAbort is not an EcourtsError and propagates)
                last = e
                log.warning("Request attempt %d of %d failed: %s", n, tries, e)
                self._sleep(0.3 * n)
        raise last  # type: ignore[misc]

    # -- pieces
    def fetch_business(self, h: Dict[str, Any], cnr: str, raw: List[Dict[str, Any]]) -> None:
        body = vb_body(h["vb_args"], self.loc)
        j = self._retry(lambda: self._call("home/viewBusiness", body, raw, cnr, "data_list"))
        h["business"] = parsers.parse_business(j["data_list"])
        h["fetched"] = True
        h["error"] = None

    def fetch_ia(self, ia: Dict[str, Any], cnr: str, raw: List[Dict[str, Any]]) -> None:
        body = ia_body(ia["args"], self.loc)
        j = self._retry(lambda: self._call("home/viewIABusiness", body, raw, cnr, "data_list"))
        ia["business"] = parsers.parse_ia_business(j["data_list"])
        ia["fetched"] = True
        ia["error"] = None

    def fetch_pdf(self, o: Dict[str, Any], cnr: str, raw: List[Dict[str, Any]]) -> None:
        body = pdf_body(o["pdf_args"])

        def once():
            j = self._call("home/display_pdf", body, raw, cnr, "order")
            resp = self.s.get(j["order"], validator=lambda r: pdfmod.is_pdf(r.content))
            info = pdfmod.save_pdf(resp.content, self.pdf_dir)
            if (self.cfg.scrape_mode == FINAL_JUDGMENTS or self.cfg.scrape_mode.startswith(CUSTOM_PREFIX)) and info["error"]:
                raise BadContent("The downloaded order could not be read as a PDF")
            return j["order"], info

        url, info = self._retry(once)
        o["pdf_url"], o["pdf"], o["fetched"], o["error"] = url, info, True, None

    def fetch_ack(self, case: Dict[str, Any], cnr: str, raw: List[Dict[str, Any]]) -> Dict[str, Any]:
        j = self._retry(lambda: self._call(case["ack_url"], {}, raw, cnr, "ack_details"), 2)
        ack = parsers.parse_ack(j["ack_details"])
        ack["fetched"] = True
        return ack

    def _fetch_details(self, case, raw):
        cnr = case["cnr"]
        missing: List[str] = []

        fails = 0
        for h in case["hearings"]:
            if not h["vb_args"]:
                continue
            if fails >= self.MAX_CONSEC_FAIL:
                h["fetched"], h["error"] = False, "skipped after repeated failures"
                missing.append(f"business seq={h['seq']}")
                continue
            try:
                self.fetch_business(h, cnr, raw)
                fails = 0
            except EcourtsError as e:
                fails += 1
                h["fetched"], h["error"] = False, str(e)[:300]
            if not h.get("fetched"):
                missing.append(f"business seq={h['seq']}")

        for ia in case["interim_applications"]:
            if not ia["args"]:
                continue
            if len(ia["args"]) < len(parsers.IA_ARG_NAMES):
                missing.append(f"ia seq={ia['seq']}")
                continue
            try:
                self.fetch_ia(ia, cnr, raw)
            except EcourtsError as e:
                ia["fetched"], ia["error"] = False, str(e)[:300]
                missing.append(f"ia seq={ia['seq']}")

        if self.cfg.fetch_pdfs:
            for o in case["orders"]:
                if not o["pdf_args"]:
                    continue
                try:
                    self.fetch_pdf(o, cnr, raw)
                except EcourtsError as e:
                    o["fetched"], o["error"] = False, str(e)[:300]
                    missing.append(f"pdf seq={o['seq']}")
        else:
            missing += [f"pdf seq={o['seq']}" for o in case["orders"] if o["pdf_args"]]

        ack = None
        if case["ack_url"]:
            try:
                ack = self.fetch_ack(case, cnr, raw)
            except EcourtsError as e:
                ack = {"fetched": False, "error": str(e)[:300], "fields": {}}
                missing.append("ack")

        return ack, missing

    def _select_case_data(self, case, row):
        """Restrict the parsed overview before fetching or persisting linked details."""
        mode = self.cfg.scrape_mode
        if mode == COMPLETE:
            return {}
        excluded = capture_scope(mode).excluded
        coverage = {section: "excluded" for section in excluded}
        capture = {"mode": mode, "coverage": coverage}
        for section in ("orders", "hearings", "processes", "main_matters", "interim_applications", "extra_sections"):
            if section in excluded:
                case[section] = []
        if "ack" in excluded:
            case["ack_url"] = ""
        if mode == CASE_HEARINGS:
            case["details_extra"] = {}
            case["status_extra"] = {}
            return {"capture": capture}

        if mode.startswith(CUSTOM_PREFIX):
            if "parties" in excluded:
                case["petitioners"] = case["respondents"] = []
            if "acts" in excluded:
                case["acts"] = []
            if "extra_sections" in excluded:
                case["details_extra"] = {}
                case["status_extra"] = {}
            if "hearings" in excluded:
                case["warnings"] = [warning for warning in case["warnings"] if warning != "no hearings table found"]
            selected = []
            documents = {}
            for order in case["orders"]:
                classification = parsers.classify_order(order)
                section = parsers.classify_order({"section": order["section"]})
                # Keep conflicting labels visible, but include links filed under final orders.
                group = ("final_orders_and_judgments"
                         if {classification, section} & {"final_order", "judgment"} else "other_orders")
                if group in excluded:
                    continue
                status = "unavailable" if self.cfg.fetch_pdfs else "excluded"
                if not self.cfg.fetch_pdfs:
                    order["pdf_args"] = None
                documents[str(order["seq"])] = {"classification": classification, "pdf_status": status,
                                                "group": group}
                selected.append(order)
            case["orders"] = selected
            capture["documents"] = documents
            return {"capture": capture}

        case["case_number"] = case["case_number"] or row.get("case_number")
        case["case_type"] = case["case_type"] or row.get("case_type")
        case["court_name"] = case["court_name"] or row.get("court_name")
        identity = {"cnr", "case_number", "case_type", "case_type_raw", "court_name", "case_status",
                    "decision_date", "decision_date_iso", "orders"}
        for key, value in case.items():
            if key not in identity:
                case[key] = type(value)() if isinstance(value, (list, dict)) else None

        documents = {}
        selected = []
        for order in case["orders"]:
            classification = parsers.classify_order(order)
            if classification == "interim":
                continue
            status = "uncertain" if classification == "uncertain" else "unavailable"
            if classification != "uncertain" and not self.cfg.fetch_pdfs:
                status = "excluded"
            documents[str(order["seq"])] = {"classification": classification, "pdf_status": status}
            if status in {"uncertain", "excluded"}:
                order["pdf_args"] = None
            selected.append(order)
        case["orders"] = selected
        capture["documents"] = documents
        return {"capture": capture}

    def _capture_coverage(self, case, flags, ack):
        if not flags:
            return
        capture = flags["capture"]
        coverage = capture["coverage"]
        coverage["case_information"] = "captured" if all(
            case.get(key) for key in ("case_number", "case_type", "case_status", "court_name")
        ) else "unavailable"
        custom = capture["mode"].startswith(CUSTOM_PREFIX)
        if custom:
            documents = capture["documents"]
            values = dict(case, parties=case["petitioners"] + case["respondents"], ack=ack,
                          extra_sections=case["extra_sections"] or case["details_extra"] or case["status_extra"])
            for group in ("other_orders", "final_orders_and_judgments"):
                values[group] = any(document["group"] == group for document in documents.values())
            for section in CAPTURE_SECTIONS:
                if section not in coverage:
                    coverage[section] = "captured" if values[section] else "unavailable"
            for section, incomplete in (
                ("interim_applications", any(item.get("error") or
                 (item.get("args") and not item.get("fetched")) for item in case["interim_applications"])),
                ("ack", bool(ack and ack.get("error"))),
            ):
                if incomplete:
                    coverage[section] = "failed"

        if capture["mode"] == CASE_HEARINGS or (custom and coverage["hearings"] != "excluded"):
            for section, values in (("parties", case["petitioners"] + case["respondents"]),
                                    ("acts", case["acts"]), ("hearings", case["hearings"])):
                if section not in coverage:
                    coverage[section] = "captured" if values else "unavailable"
            coverage["hearing_proceedings"] = (
                "failed" if any(h.get("error") for h in case["hearings"]) else "captured" if any(
                    (h.get("business") or {}).get("business_text") for h in case["hearings"]
                ) else "unavailable")
            capture["hearing_proceedings"] = {
                str(h["seq"]): ("failed" if h.get("error") else "captured" if
                               (h.get("business") or {}).get("business_text") else "unavailable")
                for h in case["hearings"]}
        if "documents" in capture:
            documents = capture["documents"]
            labels = {d["classification"] for d in documents.values()}
            if not custom:
                coverage["final_orders_and_judgments"] = (
                    "captured" if labels & {"final_order", "judgment"} else "uncertain" if labels else "unavailable")
            for order in case["orders"]:
                document = documents[str(order["seq"])]
                if order.get("fetched"):
                    document["pdf_status"] = "captured"
                elif order.get("error"):
                    document["pdf_status"] = "failed"

    # -- main entry
    def scrape(self, row: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Returns [main bundle, *linked bundles]. Only complete bundles can be committed."""
        t0, req0 = time.monotonic(), self.s.stats["requests"]
        raw: List[Dict[str, Any]] = []
        cnr0 = row.get("cnr", "")
        j = self._retry(lambda: self._call("home/viewHistory", dict(row["view_params"]), raw, cnr0, "data_list"))
        case = parsers.parse_case_page(j["data_list"])
        if not case["cnr"]:
            case["cnr"] = cnr0
        cnr = case["cnr"]
        if cnr0 and cnr != cnr0:
            raise EcourtsError(f"CNR on page ({cnr}) differs from search row ({cnr0})")
        flags = self._select_case_data(case, row)
        ack, missing = self._fetch_details(case, raw)
        self._capture_coverage(case, flags, ack)
        meta = {"kind": "searched", "elapsed_s": round(time.monotonic() - t0, 3),
                "requests": self.s.stats["requests"] - req0, "missing": missing, "complete": not missing,
                "search_case_number": row.get("case_number"), "flags": flags,
                "search_parties": row.get("parties") if "parties" not in capture_scope(self.cfg.scrape_mode).excluded else None}
        bundles = [{"case": case, "ack": ack, "raw": raw, "meta": meta}]

        if self.cfg.follow_main_matters and self.cfg.scrape_mode == COMPLETE:
            for m in case["main_matters"]:
                mc = m.get("cnr")
                if not mc:
                    continue
                with self.linked_lock:
                    if mc in self.linked_seen:
                        continue
                    self.linked_seen.add(mc)
                try:
                    lraw: List[Dict[str, Any]] = []
                    lj = self._retry(lambda: self._call("cnr_status/viewCNRHistory/", {"cino": mc}, lraw, mc,
                                                        "casetype_list"), 2)
                    lcase = parsers.parse_case_page(lj["casetype_list"])
                    if not lcase["cnr"]:
                        lcase["cnr"] = mc
                    if lcase["cnr"] != mc:
                        raise EcourtsError(f"Linked case CNR differs from requested CNR {mc}")
                    lack, lmissing = self._fetch_details(lcase, lraw)
                    bundles.append({"case": lcase, "ack": lack, "raw": lraw, "meta": {
                        "kind": "linked", "parent_cnr": cnr, "complete": not lmissing, "missing": lmissing, "flags": {},
                        "elapsed_s": None, "requests": 1}})
                except EcourtsError as e:
                    case["warnings"].append(f"main matter {mc} not fetched: {e}")
                    with self.linked_lock:
                        self.linked_seen.discard(mc)
        return bundles


class Pipeline:
    def __init__(self, cfg: Config, loc: Location, spec: SearchSpec, out_dir: str,
                 solver: Optional[CaptchaSolver] = None, session_factory: Optional[Callable[..., EcourtsSession]] = None,
                 limiter: Optional[RateLimiter] = None, store: Optional[Store] = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.cfg, self.loc, self.spec, self.out_dir, self.solver = cfg, loc, spec, out_dir, solver
        os.makedirs(out_dir, exist_ok=True)
        self.pdf_dir = os.path.join(out_dir, "pdfs")
        self.store = store or Store(os.path.join(out_dir, "ecourts.db"))
        start = min(cfg.start_rps, cfg.max_rps) if cfg.auto_tune else cfg.max_rps
        self.limiter = limiter or RateLimiter(start)
        self.tuner: Optional[AutoTune] = None
        if cfg.auto_tune:
            self.tuner = AutoTune(self.limiter, cfg.max_rps, cfg.tune_step, cfg.tune_interval)
            self.limiter.tuner = self.tuner
        self.metrics = Metrics()
        self.guard = BlockGuard(cfg.block_cooldown_base, cfg.block_cooldown_max, cfg.max_block_min * 60.0)
        self.guard.on_unblock.append(self._on_unblock)
        if self.tuner:
            self.guard.on_block.append(self.tuner.note_block)
        self.gate = ConcurrencyGate(cfg.workers)
        self.governor = Governor(self.limiter, self.gate, cfg.breaker_window, cfg.breaker_threshold,
                                 cfg.breaker_cooldown)
        self.session_factory = session_factory or self._default_factory
        self._sleep = sleep
        self.run_id = time.strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
        self.stop = threading.Event()
        self._lock = threading.Lock()
        self.sessions: List[EcourtsSession] = []
        self.linked_seen: set = set()
        self.linked_lock = threading.Lock()
        self.start_offset = 0
        self.counters = {"skipped": 0, "linked": 0}
        self.outcome: Dict[str, str] = {}      # cnr -> ok | incomplete | failed | pending (latest attempt)
        self.elapsed_per_case: List[float] = []

    def _default_factory(self, name: str) -> EcourtsSession:
        t = RequestsTransport(self.cfg.user_agent, self.cfg.connect_timeout, self.cfg.read_timeout)
        return EcourtsSession(self.cfg, self.loc, t, self.limiter, self.governor, name=name)

    def _on_unblock(self) -> None:
        """After a block: halve concurrency and rate (floor 1 worker / 0.5 rps) for the rest of the run."""
        old_rps, old_w = self.limiter.max_rps, self.gate.limit
        if self.tuner and self.tuner.block_rate:
            old_rps = self.tuner.block_rate          # halve the rate that actually triggered the block
        new_rps = max(0.5, old_rps / 2)
        self.limiter.max_rps = new_rps
        new_w = max(1, old_w // 2)
        self.gate.max_limit = new_w
        self.gate.set_limit(new_w)
        if self.tuner:
            self.tuner.lower_ceiling(new_rps)
        log.warning("after block: rate %.2f -> %.2f rps, concurrency %d -> %d", old_rps, new_rps, old_w, new_w)

    def _new_session(self, name: str) -> EcourtsSession:
        s = self.session_factory(name)
        if getattr(s, "guard", None) is None:
            s.guard = self.guard
        if getattr(s, "metrics", None) is None:
            s.metrics = self.metrics
        with self._lock:
            self.sessions.append(s)
        return s

    # ------------------------------------------------------------------ steps
    def search(self, session: EcourtsSession) -> Dict[str, Any]:
        if self.solver is None:
            raise EcourtsError("no CAPTCHA solver configured")
        res = run_search(session, self.solver, self.loc, self.spec, self.cfg,
                             debug_dir=os.path.join(self.out_dir, "captcha_rejected"))
        from dataclasses import asdict
        if self.cfg.scrape_mode == COMPLETE:
            try:  # keep the raw accepted search response for audit/re-parsing
                import gzip
                with gzip.open(os.path.join(self.out_dir, f"search_{self.run_id}.json.gz"), "wt", encoding="utf-8") as f:
                    json.dump(res.get("raw") or {}, f, ensure_ascii=False)
            except OSError as e:
                log.warning("could not save raw search response: %s", e)
        rows = res["rows"]
        if "parties" in capture_scope(self.cfg.scrape_mode).excluded:
            rows = [dict(row, petitioner=None, respondent=None) for row in rows]
        self.store.add_search(self.run_id, asdict(self.loc), asdict(self.spec), res["attempts"], res["total"],
                              rows)
        return res

    def _save(self, bundles: List[Dict[str, Any]]) -> bool:
        main = bundles[0]
        complete = self.store.save_case(self.run_id, main)
        linked = sum(self.store.save_case(self.run_id, b) for b in bundles[1:]) if complete else 0
        with self._lock:
            self.counters["linked"] += linked
            self.elapsed_per_case.append(main["meta"]["elapsed_s"] or 0)
        return complete

    def _before_case(self) -> None:
        """Give the dashboard a place to pause between cases."""

    def _worker(self, idx: int, q: "queue.Queue", failed: List[Dict[str, Any]], session=None) -> None:
        name = f"w{idx}"
        try:
            sess = session or self._new_session(name)
            sess.ensure_ready()
        except BlockedAbort:
            self.stop.set()
            return
        except EcourtsError as e:
            log.error("%s could not start: %s", name, e)
            self.store.record_error(self.run_id, None, "handshake", type(e).__name__, str(e))
            return
        scraper = CaseScraper(sess, self.cfg, self.loc, self.pdf_dir, self.linked_seen, self.linked_lock,
                              self._sleep)
        while not self.stop.is_set():
            try:
                row = q.get_nowait()
            except queue.Empty:
                return
            self._before_case()
            if self.stop.is_set():
                q.put(row)
                return
            self.gate.acquire()
            cnr = row.get("cnr")
            try:
                bundles = scraper.scrape(row)
                complete = self._save(bundles)
                with self._lock:
                    self.outcome[cnr] = "ok" if complete else "incomplete"
                if not complete:
                    row["_attempts"] = row.get("_attempts", 0) + 1
                    with self._lock:
                        failed.append(row)
                    log.warning("%s incomplete: %s", cnr, bundles[0]["meta"]["missing"][:5])
            except BlockedAbort:
                self.stop.set()
                with self._lock:
                    failed.append(row)       # stays 'pending' in the summary; --resume continues it
                return
            except KeyboardInterrupt:
                self.stop.set()
                with self._lock:
                    failed.append(row)
                raise
            except Exception as e:  # noqa: BLE001 - one bad case must not kill the worker
                log.warning("%s failed: %s: %s", cnr, type(e).__name__, e)
                self.store.record_error(self.run_id, cnr, "case", type(e).__name__, str(e),
                                        getattr(e, "status", None))
                row["_attempts"] = row.get("_attempts", 0) + 1
                with self._lock:
                    self.outcome[cnr] = "failed"
                    failed.append(row)
                if isinstance(e, (SessionInvalid, HttpFailure, BadContent)):
                    try:
                        sess.recover()
                    except EcourtsError as e2:
                        log.error("%s cannot recover session: %s", name, e2)
                        return
            finally:
                self.gate.release()

    def _run_pool(self, rows: List[Dict[str, Any]], reuse: Optional[EcourtsSession] = None) -> List[Dict[str, Any]]:
        q: "queue.Queue" = queue.Queue()
        for r in rows:
            q.put(r)
        failed: List[Dict[str, Any]] = []
        n = max(1, min(self.cfg.workers, len(rows)))
        threads = []
        try:
            for i in range(n):
                t = threading.Thread(target=self._worker, args=(i, q, failed, reuse if i == 0 else None),
                                     name=f"worker-{i}", daemon=True)
                t.start()
                threads.append(t)
            for t in threads:
                while t.is_alive():
                    t.join(0.5)
        except BaseException:
            self.stop.set()
            self.guard.cancel()
            for t in threads:
                t.join()
            raise
        leftovers = []
        while True:
            try:
                leftovers.append(q.get_nowait())
            except queue.Empty:
                break
        return failed + leftovers

    # ------------------------------------------------------------------ run
    def run(self, rows: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Full run. ``rows`` (search-result dicts) may be supplied to skip the search step."""
        from dataclasses import asdict
        self.store.start_run(self.run_id, {"cfg": self.cfg.to_dict(), "loc": asdict(self.loc),
                                           "spec": asdict(self.spec)})
        t_start = time.monotonic()
        coord = self._new_session("search")
        search_info: Dict[str, Any] = {}
        if rows is None:
            try:
                res = self.search(coord)
                rows, search_info = res["rows"], {"attempts": res["attempts"], "total": res["total"]}
            except BlockedAbort:
                rows = []
                self.stop.set()
        total_rows = len(rows)
        eligible = ordered_case_rows(rows)
        todo = []
        done = self.store.completed_cnrs(scrape_mode=self.cfg.scrape_mode) if self.cfg.resume else set()
        for r in eligible[self.start_offset:]:
            if r["cnr"] in done:
                self.counters["skipped"] += 1
                continue
            todo.append(r)
        if self.cfg.limit:
            todo = todo[: self.cfg.limit]
        self.linked_seen.update(row["cnr"] for row in eligible)
        self.outcome.update({r["cnr"]: "pending" for r in todo})
        log.info("run %s: %d search rows, %d to scrape, %d skipped (resume)", self.run_id, total_rows, len(todo),
                 self.counters["skipped"])

        t_pool = time.monotonic()
        pending = todo
        reuse = coord
        failed: List[Dict[str, Any]] = []
        try:
            for rnd in range(self.cfg.case_retries + 1):
                if not pending or self.guard.aborted:
                    break
                if rnd:
                    log.info("retry round %d: %d case(s)", rnd, len(pending))
                    self._sleep(min(5.0, 1.0 * rnd))
                failed = self._run_pool(pending, reuse)
                reuse = None
                pending = failed
        except KeyboardInterrupt:
            log.warning("interrupted; summarising what was saved")
        pool_wall = time.monotonic() - t_pool
        blocked_s = self.guard.blocked_time()
        suspect = self.store.flag_suspect_main_filing()
        c = self.counters
        ok_n = sum(1 for v in self.outcome.values() if v == "ok")
        failed_cnrs = sorted(k for k, v in self.outcome.items() if v != "ok")
        reqs = sum(s.stats["requests"] for s in self.sessions)
        summary = {
            "run_id": self.run_id, "scrape_mode": self.cfg.scrape_mode,
            "search_rows": total_rows, "scheduled": len(todo), "ok": ok_n,
            "starting_case": todo[0]["cnr"] if todo else None,
            "incomplete_final": sum(1 for v in self.outcome.values() if v == "incomplete"),
            "failed_final": len(failed_cnrs),
            "failed_cnrs": failed_cnrs, "skipped_resume": c["skipped"],
            "linked_main_matters": c["linked"], "workers": self.cfg.workers, "max_rps": self.cfg.max_rps,
            "effective_concurrency": self.gate.limit, "breaker_trips": self.governor.trips,
            "handshakes": sum(s.stats["handshakes"] for s in self.sessions),
            "recoveries": sum(s.stats["recoveries"] for s in self.sessions),
            "retries": sum(s.stats["retries"] for s in self.sessions), "requests": reqs,
            "search": search_info, "wall_s_total": round(time.monotonic() - t_start, 3),
            "wall_s_scrape": round(pool_wall, 3),
            "s_per_case": round(pool_wall / ok_n, 3) if ok_n else None,
            "cases_per_min": round(ok_n * 60 / pool_wall, 2) if ok_n and pool_wall else None,
            "requests_per_s": round(reqs / pool_wall, 2) if pool_wall else None,
            "avg_case_elapsed_s": round(sum(self.elapsed_per_case) / len(self.elapsed_per_case), 3)
            if self.elapsed_per_case else None,
            "aborted": "blocked" if self.guard.aborted else None, "blocks": self.guard.blocks,
            "total_blocked_s": round(blocked_s, 3), "probes": self.guard.probes,
            "cooldowns_s": [round(c, 1) for c in self.guard.cooldowns],
            "final_rps": self.limiter.max_rps, "final_workers": self.gate.limit,
            "tolerated_rps": self.tuner.tolerated if self.tuner else None,
            "request_stats": self.metrics.snapshot(),
            "s_per_case_excl_blocked": round(max(pool_wall - blocked_s, 0) / ok_n, 3) if ok_n else None,
            "suspect_main_filing_numbers": suspect, "db_counts": self.store.counts(),
        }
        if self.cfg.scrape_mode != COMPLETE:
            summary["mode_complete"] = ok_n
            summary["comprehensive_complete"] = 0
            summary["case_failures"] = {cnr: self.outcome[cnr] for cnr in failed_cnrs}
        self.store.finish_run(self.run_id, summary)
        with open(os.path.join(self.out_dir, "summary.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2, ensure_ascii=False)
        return summary
