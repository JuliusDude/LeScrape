"""Local browser interface for V2. Start from the repository with python -m webapp.server."""
import base64
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_from_directory
from V2.config import COMPLETE, FINAL_JUDGMENTS, SCRAPE_MODES, Config, Location, SearchSpec, selection_mode
from V2.export import export_all
from V2.pipeline import Pipeline, ordered_case_rows
from V2.run_lock import ScrapeInProgress, reserve_scrape

ROOT = Path(__file__).resolve().parent
app = Flask(__name__, static_folder=None)
app.config.update(MAX_CONTENT_LENGTH=8192, TRUSTED_HOSTS=["localhost", "127.0.0.1"])
from . import results
app.register_blueprint(results.library)
from .catalog import catalog
app.add_url_rule("/api/options/<level>", view_func=catalog)
lock = threading.Condition()
job = {"state": "Ready"}
active = {"Starting", "Running", "Pausing", "Paused", "Awaiting CAPTCHA", "Choose limit", "Cancelling", "Exporting"}
INPUT_TIMEOUT_SECONDS = 600


@app.before_request
def local_requests():
    if request.method == "POST" and (not request.is_json or request.headers.get("Origin") != request.host_url.rstrip("/")):
        abort(403)


def display_reason(message):
    # Upstream exceptions may contain raw portal responses, URLs and session credentials.
    text = str(message).split(": {", 1)[0]
    text = re.sub(r"https?://[^\s]+", "[portal URL]", text)
    text = re.sub(r"(?i)(token|cookie|captcha_code)\s*[:=]\s*[^\s,]+", r"\1=[hidden]", text)
    return " ".join(text.split())[:400]


def issue(level, stage, message, cnr=None):
    with lock:
        events = job.setdefault("events", [])
        job["eventCount"] = job.get("eventCount", 0) + 1
        events.append(dict(id=job["eventCount"], at=time.time(), level=level, stage=stage,
                           message=display_reason(message), cnr=cnr))
        del events[:-100]


class RunLog(logging.Handler):
    stages = {"http":"Portal connection", "ratelimit":"Portal request limit",
              "captcha":"CAPTCHA", "pipeline":"Case capture"}

    def emit(self, record):
        if record.levelno < logging.WARNING:
            return
        message = record.getMessage()
        cnr = re.search(r"\b[A-Z]{4}[0-9]{12}\b", message)
        issue("Error" if record.levelno >= logging.ERROR else "Warning",
              self.stages.get(record.name.split(".")[-1], "Scraper"), message,
              cnr.group() if cnr else None)


class BrowserSolver:
    name = "manual"

    def solve(self, image):
        with lock:
            if job.get("challengeAnswered"):
                issue("Warning", "CAPTCHA", "The search requires another CAPTCHA. Enter the new challenge.")
            job.update(state="Awaiting CAPTCHA", image=base64.b64encode(image).decode(), challenge=secrets.token_hex(8), answer=None)
            if not lock.wait_for(lambda: job["answer"] is not None, timeout=INPUT_TIMEOUT_SECONDS):
                raise TimeoutError("CAPTCHA entry timed out. Start a new capture.")
            answer = job.pop("answer")
            job.update(state="Running", image=None, challenge=None)
            return answer


class SearchCancelled(Exception):
    """The user cancelled before any cases were scheduled."""


class BrowserPipeline(Pipeline):
    def search(self, session):
        with lock:
            job["stage"] = "Portal search"
        result = super().search(session)
        candidates = [(row["cnr"], row.get("case_number") or "") for row in ordered_case_rows(result["rows"])]
        available = len(candidates)
        with lock:
            job.update(available=available)
            if available:
                job.update(state="Choose limit", selection=secrets.token_hex(8), case_candidates=candidates)
                lock.notify_all()
                try:
                    if not lock.wait_for(lambda: job.get("limit") is not None or job["state"] == "Cancelling",
                                         timeout=INPUT_TIMEOUT_SECONDS):
                        raise TimeoutError("Case limit selection timed out. Start a new capture.")
                    if job["state"] == "Cancelling":
                        raise SearchCancelled()
                finally:
                    job.pop("case_candidates", None)
                self.cfg.limit = job["limit"]
                self.start_offset = job["start_offset"]
        return result

    def _before_case(self):
        with lock:
            if job["state"] == "Pausing":
                job["state"] = "Paused"
                lock.notify_all()
            while job["state"] == "Paused" and not self.stop.is_set():
                lock.wait(timeout=0.5)

    def _save(self, bundles):
        complete = super()._save(bundles)
        for bundle in bundles:
            case = bundle["case"]
            cnr = case["cnr"]
            for warning in case.get("warnings", []):
                issue("Warning", "Case details", warning, cnr)
            for key, stage in (("hearings", "Hearing"), ("orders", "Order PDF"), ("interim_applications", "Interim application")):
                for item in case.get(key, []):
                    reason = item.get("error")
                    if not reason and key == "hearings" and item.get("fetched") and not (item.get("business") or {}).get("business_text"):
                        reason = "The hearing detail returned no extracted proceedings text. Review the source record."
                    if reason:
                        issue("Warning", stage, f"Entry {item.get('seq')}: {reason}", cnr)
            ack = bundle.get("ack") or {}
            if ack.get("error"):
                issue("Warning", "Acknowledgement", ack["error"], cnr)
            capture = bundle["meta"]["flags"].get("capture", {})
            if capture.get("mode") == FINAL_JUDGMENTS:
                result = capture["coverage"]["final_orders_and_judgments"]
                if result == "unavailable":
                    issue("Info", "Final orders and judgments", "The portal listed no final order or judgment.", cnr)
                for order in case["orders"]:
                    document = capture["documents"][str(order["seq"])]
                    if document["pdf_status"] == "uncertain":
                        issue("Info", "Final orders and judgments", "An order could not be classified with confidence.", cnr)
                    elif document["pdf_status"] == "unavailable":
                        issue("Info", "Final orders and judgments", "The portal listed a document without a downloadable PDF.", cnr)
                    elif (order.get("pdf") or {}).get("needs_ocr"):
                        issue("Info", "Order PDF", "The captured PDF needs OCR to extract text.", cnr)
            if self.outcome.get(cnr) in ("incomplete","failed") and bundle["meta"]["complete"]:
                issue("Recovered", "Case capture", "Case saved successfully on retry.", cnr)
        return complete


@app.post("/api/limit")
def select_limit():
    data = request.get_json()
    with lock:
        if not isinstance(data, dict) or job["state"] != "Choose limit" or data.get("selection") != job["selection"]:
            abort(409)
        value = data.get("limit")
        if type(value) is not int or not 1 <= value <= job["available"]:
            return jsonify(error=f"Choose between 1 and {job['available']} cases."), 400
        requested = data.get("starting_case", "")
        if not isinstance(requested, str) or len(requested) > 100:
            return jsonify(error="Enter a CNR or a full case number."), 400
        offset = 0
        starting_case = None
        if requested.strip():
            key = re.sub(r"[.\s]+", "", requested).casefold()
            candidates = job["case_candidates"]
            matches = [i for i, (cnr, _) in enumerate(candidates) if cnr.casefold() == key]
            if not matches and key:
                matches = [i for i, (_, number) in enumerate(candidates)
                           if re.sub(r"[.\s]+", "", number).casefold() == key]
            if not matches:
                return jsonify(error="Starting case was not found in these search results. Check the CNR, case number, or search filters."), 400
            if len(matches) > 1:
                return jsonify(error="More than one result has that case number. Enter the CNR to choose the starting case."), 400
            offset = matches[0]
            remaining = len(candidates) - offset
            if value > remaining:
                available_text = "Only 1 case is available" if remaining == 1 else f"Only {remaining} cases are available"
                return jsonify(error=f"{available_text} from that starting case. Lower the limit or choose an earlier case."), 400
            cnr, number = candidates[offset]
            starting_case = number or cnr
        job.update(limit=value, start_offset=offset, starting_case=starting_case, state="Running", stage="Case capture")
        lock.notify_all()
    return jsonify(accepted=True)


@app.post("/api/cancel-search")
def cancel_search():
    data = request.get_json()
    with lock:
        if not isinstance(data, dict) or job["state"] != "Choose limit" or data.get("selection") != job["selection"]:
            return jsonify(error="This search has already ended or started capturing cases."), 409
        job["state"] = "Cancelling"
        lock.notify_all()
    return jsonify(accepted=True)


@app.post("/api/pause")
def pause_capture():
    data = request.get_json()
    if not isinstance(data, dict) or type(data.get("paused")) is not bool:
        return jsonify(error="Choose whether to pause or resume the capture."), 400
    with lock:
        if not job.get("control") or data.get("control") != job["control"]:
            return jsonify(error="This capture is no longer active."), 409
        if job.get("stage") != "Case capture" or job["state"] not in {"Running", "Pausing", "Paused"}:
            return jsonify(error="Pause and resume are available during case capture."), 409
        if data["paused"]:
            if job["state"] == "Running":
                job["state"] = "Pausing"
        else:
            job["state"] = "Running"
            lock.notify_all()
        return jsonify(state=job["state"])


def run(config, location, search, directory, reservation):
    pipeline = None
    state = "Failed"
    logger = logging.getLogger("V2")
    handler = RunLog()
    logger.addHandler(handler)
    try:
        pipeline = BrowserPipeline(config, location, search, str(directory), solver=BrowserSolver())
        summary = pipeline.run()
        with lock:
            job.update(state="Exporting", stage="Export", summary=summary)
        if summary.get("aborted"):
            issue("Error", "Case capture", f"Capture stopped: {summary['aborted']}.")
        for cnr in summary.get("failed_cnrs", []):
            issue("Error", "Case capture", "Case still incomplete or pending at the end of capture.", cnr)
        export_all(pipeline.store, str(directory))
        state = "Complete" if not any(summary.get(k) for k in ("aborted", "failed_final", "incomplete_final")) else "Partial"
    except SearchCancelled:
        state = "Cancelled"
    except Exception as exc:
        with lock:
            stage = job.get("stage", "Starting capture")
            reason = f"{stage} failed ({type(exc).__name__}): {display_reason(exc)}"
            issue("Error", stage, reason)
            job["error"] = reason
    finally:
        try:
            logger.removeHandler(handler)
            if pipeline:
                pipeline.store.close()
        finally:
            with lock:
                reservation.close()
                if state == "Cancelled":
                    job.clear()
                job.update(state=state, ended=time.time(), image=None, challenge=None)
                lock.notify_all()


@app.post("/api/run")
def start():
    data = request.get_json()
    patterns = {"state": r"[0-9]{1,3}", "district": r"[0-9]{1,4}", "complex": r"[0-9]{1,12}",
                "establishment": r"[0-9]{0,5}", "type": r"[0-9]{1,5}(\^[0-9]{1,5})?",
                "year": r"[0-9]{4}", "status": r"Disposed|Pending|Both"}
    if not isinstance(data, dict) or any(not re.fullmatch(pattern, str(data.get(key, ""))) for key, pattern in patterns.items()):
        return jsonify(error="Check the court codes, year, status, and case limit."), 400
    mode = data.get("scrape_mode", COMPLETE)
    if not isinstance(mode, str) or mode not in SCRAPE_MODES:
        return jsonify(error="Invalid scrape_mode. Choose " + ", ".join(SCRAPE_MODES) + "."), 400
    if "capture_sections" in data:
        try:
            mode = selection_mode(data["capture_sections"])
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
    output = data.get("output_directory", "")
    if not isinstance(output, str) or "\x00" in output:
        return jsonify(error="Enter a valid save folder path."), 400
    parent = results.OUTPUT
    if output.strip():
        parent = Path(output.strip())
        if not parent.is_absolute():
            return jsonify(error="Enter the full save folder path."), 400
        try:
            parent = parent.resolve()
        except (OSError, RuntimeError, ValueError):
            return jsonify(error="Could not resolve the save folder path."), 400
    with lock:
        if job["state"] in active:
            return jsonify(error="A run is already in progress."), 409
        directory = parent / ("web_" + time.strftime("%Y%m%d_%H%M%S_") + secrets.token_hex(3))
        config = Config(max_block_min=0, scrape_mode=mode)
        location = Location(*(str(data[k]) for k in ("state", "district", "complex", "establishment")))
        location.differ_mast_est = "N" if data.get("flag") == "N" else "Y"
        search = SearchSpec(data["type"], str(data["year"]), data["status"])
        try:
            reservation = reserve_scrape()
        except ScrapeInProgress as exc:
            return jsonify(error=str(exc)), 409
        except OSError:
            app.logger.exception("Could not reserve the local scrape lock.")
            return jsonify(error="Could not reserve the local scrape lock."), 503
        try:
            directory.mkdir(parents=True)
            results.register_run_directory(directory)
        except OSError:
            reservation.close()
            app.logger.exception("Could not prepare the run output folder.")
            return jsonify(error="Could not create a run folder at that save location. Check the path and write permissions."), 400
        try:
            threading.Thread(target=run, args=(config, location, search, directory, reservation),
                             daemon=True).start()
        except BaseException:
            reservation.close()
            raise
        job.clear()
        job.update(state="Starting", started=time.time(), directory=str(directory), limit=config.limit,
                   scrape_mode=mode, control=secrets.token_hex(8))
    return jsonify(started=True), 202


@app.post("/api/folders")
def browse_folders():
    data = request.get_json()
    value = data.get("directory", "") if isinstance(data, dict) else None
    if not isinstance(value, str) or "\x00" in value:
        return jsonify(error="Enter a valid save folder path."), 400
    selected = Path(value.strip()) if value.strip() else results.OUTPUT
    if not selected.is_absolute():
        return jsonify(error="Enter the full save folder path."), 400
    try:
        if not value.strip() and not selected.is_dir():
            selected = selected.parent if selected.parent.is_dir() else Path.home()
        directory = selected.resolve(strict=True)
        with os.scandir(directory) as entries:
            children = sorted((entry.name for entry in entries if entry.is_dir(follow_symlinks=False)),
                              key=str.casefold)
    except (OSError, RuntimeError, ValueError):
        return jsonify(error="This folder could not be opened. Choose a different folder or type its path."), 400
    if os.name == "nt":
        from ctypes import windll

        mask = windll.kernel32.GetLogicalDrives()
        drives = [f"{chr(65 + index)}:\\" for index in range(26) if mask & (1 << index)]
    else:
        drives = [directory.anchor]
    return jsonify(directory=str(directory),
                   parent=str(directory.parent) if directory != directory.parent else None,
                   drives=drives, folders=[{"name": name, "path": str(directory / name)} for name in children])


@app.post("/api/captcha")
def answer():
    data = request.get_json()
    if not isinstance(data, dict) or not re.fullmatch(r"[a-zA-Z0-9]{6}", str(data.get("text", ""))):
        abort(400)
    with lock:
        if job["state"] != "Awaiting CAPTCHA" or data.get("challenge") != job["challenge"] or job.get("answer") is not None:
            abort(409)
        job["challengeAnswered"] = True
        job["answer"] = data["text"].lower()
        lock.notify_all()
    return jsonify(accepted=True)


@app.get("/api/status")
def status():
    with lock:
        result = {k: v for k, v in job.items() if k not in {"answer", "case_candidates"}}
    result["events"] = list(result.get("events", []))
    result.update(saved=0, complete=0, default_output_directory=str(results.OUTPUT))
    if result.get("directory"):
        db = Path(result["directory"]) / "ecourts.db"
        if db.exists():
            try:
                conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
                try:
                    result["saved"], result["complete"] = conn.execute("select count(*),coalesce(sum(complete),0) from cases").fetchone()
                finally:
                    conn.close()
            except sqlite3.OperationalError:
                result["progressError"] = "Saved-case counts are temporarily unavailable. Retrying."
    if result.get("scrape_mode", COMPLETE) != COMPLETE:
        result["mode_complete"] = result["complete"]
        result["complete"] = 0
    return jsonify(result)


@app.get("/download/<name>")
def download(name):
    with lock:
        if name not in {"cases.csv", "cases.xlsx", "hearings.csv", "orders.csv", "capture.json"} or job["state"] not in {"Complete", "Partial"}:
            abort(404)
        directory = job["directory"]
    return send_from_directory(directory, name, as_attachment=True)


@app.get("/")
@app.get("/<path:asset>")
def frontend(asset="index.html"):
    return send_from_directory(ROOT / "dist", asset)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8765, threaded=True)
