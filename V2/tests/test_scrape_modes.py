"""Portable coverage using synthetic case responses with the existing fake portal."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import pymupdf

from V2.__main__ import build_parser, main
from V2.captcha import CallableSolver
from V2.config import CAPTURE_SECTIONS, CASE_HEARINGS, COMPLETE, FINAL_JUDGMENTS, Config, Location, SearchSpec, selection_mode
from V2.excel_case import build_workbook
from V2.export import export_all
from V2.http import EcourtsSession
from V2.parsers import classify_order
from V2.pipeline import Pipeline
from V2.ratelimit import RateLimiter
from V2 import run_lock
from V2.store import CaptureModeMismatch, Store
from V2.tests import fakes
from V2.view import render


CNR = "ZZZZ000000012026"
SEARCH = f"""Total number of cases: 1
<table><tr><th colspan="3">Synthetic Court</th></tr>
<tr><td>1</td><td>EX/1/2026</td><td>Synthetic Applicant<br>vs<br>Synthetic Respondent
<a onclick="viewHistory('1','{CNR}','3','3','20','1','3','CS','Y')">View</a></td></tr></table>"""
DETAILS = f"""
<h2>Synthetic Court</h2><h3>Case Details</h3>
<table><tr><th>CNR Number</th><td>{CNR}</td></tr><tr><th>Case Type</th><td>EX</td></tr>
<tr><th>Registration Number</th><td>1/2026</td></tr><tr><th>Filing Date</th><td>01-01-2026</td></tr></table>
<a onclick="display_case_acknowlegement('home/case_acknowlegement')">Acknowledgement</a>
<h3>Case Status</h3><table><tr><th>Case Status</th><td>Disposed</td></tr>
<tr><th>Decision Date</th><td>02-03-2026</td></tr></table>
<h3>Petitioner and Advocate</h3><ul><li>1) Synthetic Applicant<br>Advocate: Synthetic Counsel</li></ul>
<h3>Acts</h3><table><tr><td>Synthetic act</td><td>10</td></tr></table>
<h3>Case History</h3><table><tr><td>Synthetic Judge</td>
<td><a onclick="viewBusiness('1','{CNR}','3','20','3','1','1','20-08-2025','1','1','1')">01-02-2026</a></td>
<td>02-03-2026</td><td>Hearing</td></tr></table>
<h3>IA Status</h3><table><tr><td><a onclick="viewIABusiness('1','IA','3','4','5','6','7')">IA/1/2026</a></td>
<td>Synthetic Applicant</td><td>01-01-2026</td><td>02-02-2026</td><td>Pending</td></tr></table>"""
INTERIM = """<h3>Interim Orders</h3><table><tr><td>1</td><td>04-03-2026</td>
<td><a onclick="displayPdf('1','2','3','interim','5')">Interim document</a></td></tr></table>"""
FINAL = """<h3>Final Orders / Judgements</h3><table><tr><td>2</td><td>02-03-2026</td>
<td><a onclick="displayPdf('1','2','3','final','5')">Final document</a></td></tr>
<tr><td>3</td><td>02-03-2026</td><td>Final document without link</td></tr></table>"""
JUDGMENT = """<h3>Judgments</h3><table><tr><td>4</td><td>02-03-2026</td>
<td><a onclick="displayPdf('1','2','3','judgment','5')">Judgment document</a></td></tr></table>"""
UNKNOWN = """<h3>Orders</h3><table><tr><td>5</td><td>05-03-2026</td>
<td><a onclick="displayPdf('1','2','3','unknown','5')">Unclassified document</a></td></tr></table>"""


class TestCaptureModes(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 72), "Synthetic order text")
            text_pdf = doc.tobytes()
        with pymupdf.open() as doc:
            doc.new_page()
            blank_pdf = doc.tobytes()
        inputs = {
            "casestatus_index.html": """<input id='app_token' value="offline"><script src="components.js?v=1"></script>""",
            "components.js": """function ajaxCall() { var delimeter = "fd794rfh"; return {"delimeter": delimeter, "Ajfeh753tr": delimeter}; }""",
            "submit_case_type_ok.json": json.dumps({"case_data": SEARCH}),
            "submit_case_type_rejected.json": json.dumps({"div_captcha": '<img src="securimage_show.php">'}),
            "set_data.txt": json.dumps({"status": 1}),
            "viewBusiness.txt": json.dumps({"data_list": "<table><tr><td>Business</td><td>:</td><td>Synthetic proceedings</td></tr></table>"}),
            "viewIABusiness.txt": json.dumps({"data_list": fakes.IA_BUSINESS_SYNTHETIC, "status": 1}),
            "ack.txt": json.dumps({"ack_details": "<table><tr><td>Decree Holder</td><td>Synthetic Applicant</td></tr></table>"}),
            "order_0.pdf": text_pdf,
            "order_1.pdf": blank_pdf,
            "captcha_sample.png": bytes.fromhex("89504e470d0a1a0a") + bytes(120),
        }
        for fixture in (patch.object(fakes, "fx", side_effect=lambda name, mode="r": inputs[name]),
                        patch.object(fakes, "live_cnrs", return_value=[CNR]),
                        patch.object(fakes, "live_html", return_value=DETAILS + INTERIM + FINAL + JUDGMENT + UNKNOWN)):
            fixture.start()
            self.addCleanup(fixture.stop)
        self.portal = fakes.FakeEcourts(n_rows=1)

    def pipeline(self, mode=COMPLETE, name=None, **options):
        directory = self.root / (name or mode)
        cfg = Config(scrape_mode=mode, **options)
        limiter = RateLimiter(cfg.max_rps, sleep=lambda delay: None)
        solver = CallableSolver(lambda image: fakes.GOOD_CAPTCHA)
        pipe = Pipeline(cfg, Location(), SearchSpec(), str(directory), solver=solver, limiter=limiter,
                        sleep=lambda delay: None)
        pipe.session_factory = lambda name: EcourtsSession(
            cfg, pipe.loc, fakes.FakeTransport(self.portal), limiter, pipe.governor,
            sleep=lambda delay: None, name=name)
        self.addCleanup(pipe.store.close)
        return pipe

    def test_request_counts_and_capture_scope(self):
        expectations = {
            COMPLETE: (18, 1, 1, 4, 1),
            CASE_HEARINGS: (8, 1, 0, 0, 0),
            FINAL_JUDGMENTS: (11, 0, 0, 2, 0),
        }
        for mode, counts in expectations.items():
            with self.subTest(mode=mode):
                self.portal.log.clear()
                pipe = self.pipeline(mode)
                summary = pipe.run()
                self.assertEqual((summary["scrape_mode"], summary["ok"], summary["failed_final"]), (mode, 1, 0))
                self.assertEqual((summary["requests"], self.portal.count("home/viewBusiness"),
                                  self.portal.count("home/viewIABusiness"), self.portal.count("home/display_pdf"),
                                  self.portal.count("home/case_acknowlegement")), counts)
                case = pipe.store.get_case(CNR)
                if mode == COMPLETE:
                    self.assertEqual(len(case["orders"]), 5)
                    self.assertEqual(case["complete"], 1)
                    self.assertIn("home/viewHistory", {r["endpoint"] for r in pipe.store.get_raw(CNR)})
                else:
                    self.assertEqual((case["complete"], case["mode_complete"]), (0, True))
                    self.assertNotIn("home/viewHistory", {r["endpoint"] for r in pipe.store.get_raw(CNR)})
                if mode == CASE_HEARINGS:
                    self.assertTrue(case["petitioners"])
                    self.assertEqual(case["acts"][0]["act"], "Synthetic act")
                    self.assertEqual(case["hearings"][0]["business_text"], "Synthetic proceedings")
                    self.assertEqual(case["coverage"]["orders"], "excluded")
                    self.assertEqual(case["orders"], [])
                if mode == FINAL_JUDGMENTS:
                    self.assertEqual(case["case_number"], "EX/1/2026")
                    self.assertEqual(case["hearings"], [])
                    self.assertEqual(case["petitioners"], [])
                    self.assertIsNone(case["filing_number"])
                    self.assertEqual([(o["number"], o["classification"], o["pdf_status"]) for o in case["orders"]],
                                     [("2", "final_order", "captured"), ("3", "final_order", "unavailable"),
                                      ("4", "judgment", "captured"), ("5", "uncertain", "uncertain")])
                    self.assertIn("Synthetic order text", case["orders"][0]["text"])
                    self.assertEqual(case["orders"][2]["judgment_date"], "02-03-2026")
                    self.assertEqual(case["orders"][2]["needs_ocr"], 1)

    def test_pending_case_without_final_judgment_is_saved(self):
        self.portal._live[CNR] = DETAILS.replace("Disposed", "Pending") + INTERIM
        pipe = self.pipeline(FINAL_JUDGMENTS)
        self.assertEqual(pipe.run()["ok"], 1)
        self.assertEqual(self.portal.count("home/display_pdf"), 0)
        case = pipe.store.get_case(CNR)
        self.assertEqual(case["coverage"]["final_orders_and_judgments"], "unavailable")
        self.assertEqual(case["orders"], [])

    def test_combined_checkboxes_fetch_only_selected_details(self):
        conflicting = FINAL.replace("<a onclick=", '<a aria-label="Interim Orders | Final document" onclick=')
        self.portal._live[CNR] = DETAILS + INTERIM + conflicting + JUDGMENT + UNKNOWN
        mode = selection_mode(["final_orders_and_judgments", "hearings"])
        pipe = self.pipeline(mode, name="custom-selection")
        self.assertEqual(pipe.run()["ok"], 1)
        self.assertEqual(self.portal.count("home/viewBusiness"), 1)
        self.assertEqual(self.portal.count("home/display_pdf"), 2)
        self.assertEqual(self.portal.count("home/viewIABusiness"), 0)
        self.assertEqual(self.portal.count("home/case_acknowlegement"), 0)
        case = pipe.store.get_case(CNR)
        self.assertEqual(case["hearings"][0]["business_text"], "Synthetic proceedings")
        self.assertEqual(case["petitioners"], [])
        self.assertEqual(case["coverage"]["other_orders"], "excluded")
        self.assertEqual(case["coverage"]["interim_applications"], "excluded")
        self.assertEqual([(order["number"], order["classification"], order["pdf_status"])
                          for order in case["orders"]],
                         [("2", "uncertain", "captured"), ("3", "final_order", "unavailable"),
                          ("4", "judgment", "captured")])
        output = self.root / "custom-export"
        export_all(pipe.store, str(output))
        self.assertTrue((output / "orders.csv").is_file())
        self.assertTrue((output / "hearings.csv").is_file())
        self.assertFalse((output / "parties.csv").exists())
        self.assertEqual(json.loads((output / "capture.json").read_text())["scrape_mode"], mode)
        self.assertIn("Capture scope", render(case))
        self.assertIn("Capture", build_workbook(case).sheetnames)

    def test_other_orders_exclude_final_documents(self):
        pipe = self.pipeline(selection_mode(["other_orders"]), name="other-orders")
        self.assertEqual(pipe.run()["ok"], 1)
        self.assertEqual(self.portal.count("home/viewBusiness"), 0)
        self.assertEqual(self.portal.count("home/display_pdf"), 2)
        self.assertEqual([order["number"] for order in pipe.store.get_case(CNR)["orders"]], ["1", "5"])

    def test_conflicting_explicit_labels_are_uncertain(self):
        self.assertEqual(classify_order({"section": "Interim Orders", "category": "Judgment"}), "uncertain")
        self.assertEqual(classify_order({"section": "Orders", "description": "Judgement"}), "judgment")
        self.assertEqual(classify_order({"section": "Orders", "order_date": "05-03-2026"}), "uncertain")

    def test_resume_scope_and_publication_precedence(self):
        hearing = self.pipeline(CASE_HEARINGS)
        hearing.run()
        with self.assertRaises(CaptureModeMismatch):
            self.pipeline(COMPLETE, name=CASE_HEARINGS, resume=True).run()
        resumed = self.pipeline(CASE_HEARINGS, resume=True).run()
        self.assertEqual((resumed["skipped_resume"], resumed["scheduled"]), (1, 0))
        self.assertEqual(hearing.store.completed_cnrs(), set())
        self.assertEqual(hearing.store.completed_cnrs(scrape_mode=CASE_HEARINGS), {CNR})
        complete = self.pipeline(COMPLETE)
        complete.run()
        library = Store(str(self.root / "library.db"))
        self.addCleanup(library.close)
        self.assertEqual(library.publish_run(hearing.store.path, hearing.run_id), 1)
        self.assertEqual(library.publish_run(complete.store.path, complete.run_id), 1)
        before = library.get_case(CNR)
        self.assertEqual(library.publish_run(hearing.store.path, hearing.run_id), 0)
        self.assertEqual(library.publish_run(complete.store.path, complete.run_id), 0)
        self.assertEqual(library.get_case(CNR), before)

    def test_failed_selected_endpoint_retries_and_stays_out_of_snapshots(self):
        self.portal.fail_business_for.add("1")
        pipe = self.pipeline(CASE_HEARINGS, case_retries=1)
        summary = pipe.run()
        self.assertEqual(summary["case_failures"], {CNR: "incomplete"})
        self.assertGreater(self.portal.count("home/viewBusiness"), 3)
        self.assertEqual(pipe.store.completed_cnrs(scrape_mode=CASE_HEARINGS), set())
        export_all(pipe.store, pipe.out_dir)
        capture = json.loads((Path(pipe.out_dir) / "capture.json").read_text())
        self.assertEqual(capture["case_failures"], {CNR: "incomplete"})

    def test_mode_specific_exports_and_legacy_results(self):
        from webapp import results, server

        complete = self.pipeline()
        complete.run()
        export_all(complete.store, complete.out_dir)
        modes = (CASE_HEARINGS, FINAL_JUDGMENTS)
        for mode in modes:
            pipe = self.pipeline(mode)
            pipe.run()
            export_all(pipe.store, pipe.out_dir)
            out = Path(pipe.out_dir)
            case = json.loads((out / "json" / (CNR + ".json")).read_text(encoding="utf-8"))
            self.assertEqual(json.loads((out / "capture.json").read_text())["scrape_mode"], mode)
            self.assertIn("mode_complete", (out / "cases.csv").read_text(encoding="utf-8-sig").splitlines()[0])
            html = render(case, str(out))
            workbook = build_workbook(case, str(out))
            self.addCleanup(workbook.close)
            self.assertIn("complete for selected mode", html)
            self.assertIn("Capture", workbook.sheetnames)
            excluded_file, excluded_sheet, anchor = (
                ("orders.csv", "Orders", "orders") if mode == CASE_HEARINGS else ("hearings.csv", "Hearings", "hearings"))
            self.assertFalse((out / excluded_file).exists())
            self.assertNotIn(excluded_sheet, workbook.sheetnames)
            self.assertNotIn(f'id="{anchor}"', html)
        with patch.object(results, "OUTPUT", self.root), server.app.test_client() as client:
            runs = client.get("/api/results").get_json()
            self.assertEqual({run["id"]: run["scrape_mode"] for run in runs},
                             {mode: mode for mode in (COMPLETE, *modes)})
            for mode in (COMPLETE, *modes):
                index = client.get(f"/api/results/{mode}").get_json()[0]
                self.assertEqual(index["complete"], int(mode == COMPLETE))
                self.assertEqual(client.get(f"/results/{mode}/case/{CNR}").status_code, 200)
            sheet = client.get(f"/api/results/{FINAL_JUDGMENTS}/sheet").get_json()[0]
            self.assertIsNone(sheet["hearings"])
            self.assertTrue(sheet["mode_complete"])

    def test_api_validation_and_cli_defaults(self):
        from webapp import server

        args = {"state": "3", "district": "20", "complex": "1030135", "establishment": "3",
                "type": "23^3", "year": "2023", "status": "Disposed"}
        headers = {"Origin": "http://localhost"}
        with (patch.object(server.threading, "Thread") as thread,
              patch.object(run_lock, "LOCK_PATH", self.root / "capture.lock"),
              patch.object(server.results, "OUTPUT", self.root / "default"),
              patch.dict(server.job, {"state": "Ready"}, clear=True)):
            client = server.app.test_client()
            for invalid in ("other", None, ["complete"]):
                rejected = client.post("/api/run", json=dict(args, scrape_mode=invalid), headers=headers)
                self.assertIn("scrape_mode", rejected.get_json()["error"])
                self.assertEqual(rejected.status_code, 400)
            for invalid in ([], None, "hearings", ["missing"], ["hearings", "hearings"], [{}]):
                rejected = client.post("/api/run", json=dict(args, capture_sections=invalid), headers=headers)
                self.assertEqual(rejected.status_code, 400)
            thread.assert_not_called()
            for fields, expected in (({}, COMPLETE), ({"scrape_mode": CASE_HEARINGS}, CASE_HEARINGS),
                                     ({"scrape_mode": FINAL_JUDGMENTS}, FINAL_JUDGMENTS),
                                     ({"capture_sections": list(CAPTURE_SECTIONS)}, COMPLETE),
                                     ({"capture_sections": ["ack", "hearings"]}, "custom:hearings,ack")):
                server.job["state"] = "Ready"
                accepted = client.post("/api/run", json=dict(args, **fields), headers=headers)
                self.assertEqual(accepted.status_code, 202)
                worker_args = thread.call_args.kwargs["args"]
                with worker_args[-1]:
                    self.assertEqual(worker_args[0].scrape_mode, expected)
                    self.assertEqual(worker_args[3].parent, self.root / "default")
                    self.assertEqual(client.get("/api/status").get_json()["scrape_mode"], expected)
        parser = build_parser()
        self.assertEqual(parser.parse_args(["run"]).scrape_mode, COMPLETE)
        self.assertEqual(parser.parse_args(["run", "--scrape-mode", FINAL_JUDGMENTS]).scrape_mode, FINAL_JUDGMENTS)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["run", "--scrape-mode", "other"])
        with contextlib.redirect_stdout(io.StringIO()):
            empty = self.root / "empty"
            empty.mkdir()
            self.assertEqual(main(["export", "--out", str(empty)]), 0)
        self.assertTrue((empty / "cases.csv").is_file())

    def test_custom_saved_run_appears_in_dashboard(self):
        from webapp import server

        default = self.root / "default"
        destination = self.root / "My captures"
        args = {"state": "3", "district": "20", "complex": "1030135", "establishment": "3",
                "type": "23^3", "year": "2023", "status": "Disposed"}
        headers = {"Origin": "http://localhost"}
        with (patch.object(run_lock, "LOCK_PATH", self.root / "capture.lock"),
              patch.object(server.results, "OUTPUT", default),
              patch.dict(server.job, {"state": "Ready"}, clear=True),
              server.app.test_client() as client):
            self.assertEqual(client.get("/api/status").get_json()["default_output_directory"], str(default))
            with patch.object(server.threading, "Thread") as thread:
                for invalid in ("relative/folder", [], "bad\x00path"):
                    result = client.post("/api/run", json=dict(args, output_directory=invalid), headers=headers)
                    self.assertEqual(result.status_code, 400)
                thread.assert_not_called()
                result = client.post("/api/run", json=dict(args, output_directory=str(destination)), headers=headers)
                self.assertEqual(result.status_code, 202)
                worker_args = thread.call_args.kwargs["args"]
                directory = worker_args[3]
                worker_args[-1].close()

            self.assertEqual(directory.parent, destination)
            self.assertEqual(client.get("/api/status").get_json()["directory"], str(directory))
            run = directory.name
            self.assertEqual(client.get(f"/api/results/{run}/sheet").get_json(), [])
            pipe = self.pipeline(name=directory)
            self.assertEqual(pipe.run()["ok"], 1)
            export_all(pipe.store, str(directory))
            pipe.store.close()

            server.job.update(state="Complete")
            self.assertEqual(client.get("/download/cases.csv").status_code, 200)
            # The saved location is available after the server loses its active job state.
            server.job.clear()
            server.job.update(state="Ready")
            self.assertEqual(client.get("/api/results").get_json()[0]["id"], run)
            self.assertEqual(client.get(f"/api/results/{run}").get_json()[0]["cnr"], CNR)
            self.assertEqual(client.get(f"/api/results/{run}/sheet").get_json()[0]["cnr"], CNR)
            self.assertEqual(client.get(f"/results/{run}/case/{CNR}").status_code, 200)
            self.assertEqual(client.post(f"/api/results/{run}/save", json={}, headers=headers).status_code, 200)

    def test_folder_picker_lists_folders_without_starting_a_run(self):
        from webapp import server

        existing = self.root / "Capture exports"
        existing.mkdir()
        (existing / "December").mkdir()
        (existing / "cases.csv").write_text("cnr", encoding="utf-8")
        headers = {"Origin": "http://localhost"}
        with (patch.dict(server.job, {"state": "Ready"}, clear=True),
              patch.object(server.results, "OUTPUT", existing),
              server.app.test_client() as client):
            response = client.post("/api/folders", json={}, headers=headers)
            self.assertEqual(response.status_code, 200)
            folder_data = response.get_json()
            self.assertEqual(Path(folder_data["directory"]), existing)
            self.assertEqual(Path(folder_data["parent"]), self.root)
            self.assertEqual([(folder["name"], Path(folder["path"])) for folder in folder_data["folders"]],
                             [("December", existing / "December")])
            next_folder = client.post("/api/folders", json={"directory": folder_data["folders"][0]["path"]},
                                      headers=headers)
            self.assertEqual(Path(next_folder.get_json()["parent"]), existing)
            self.assertEqual(client.post("/api/folders", json={"directory": "relative"}, headers=headers).status_code, 400)
            self.assertEqual(client.post("/api/folders", json={}).status_code, 403)
            self.assertEqual(server.job["state"], "Ready")

    def test_dashboard_and_other_process_share_capture_lock(self):
        from webapp import server

        path = self.root / "capture.lock"
        output = self.root / "rejected"
        args = {"state": "3", "district": "20", "complex": "1030135", "establishment": "3",
                "type": "23^3", "year": "2023", "status": "Disposed"}
        script = """from pathlib import Path
from unittest.mock import patch
import sys
from V2 import run_lock
from V2.__main__ import main

run_lock.LOCK_PATH = Path(sys.argv[1])
with patch("V2.pipeline.Pipeline", side_effect=AssertionError("Unexpected scraper startup")):
    if main(["run", "--out", sys.argv[2]]) != 2:
        raise AssertionError("The CLI did not reject the concurrent capture")
"""
        with patch.object(run_lock, "LOCK_PATH", path), patch.dict(server.job, {"state": "Ready"}, clear=True):
            with run_lock.reserve_scrape():
                result = subprocess.run([sys.executable, "-c", script, str(path), str(output)],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("already running", result.stderr)
                self.assertFalse(output.exists())
                response = server.app.test_client().post("/api/run", json=args,
                                                        headers={"Origin": "http://localhost"})
                self.assertEqual(response.status_code, 409)
                self.assertIn("already running", response.get_json()["error"])
                self.assertEqual(server.job["state"], "Ready")

            with run_lock.reserve_scrape() as reservation:
                self.assertFalse(reservation.closed)
