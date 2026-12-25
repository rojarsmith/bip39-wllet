# Usage: python tests/test_notes_server.py

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import notes_server
from notes_server import NotesFileError, NotesServer, NotesStore

ID = "731d54151a3e1dd5"
OTHER_ID = "44b22605746f768f"
RECEIVE = "m/44'/0'/0'/0/"


class StoreTest(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "notes"
        self.folder.mkdir()
        self.store = NotesStore(self.folder)
        self.file = self.folder / ("address-notes-%s.txt" % ID)

    def write(self, raw):
        self.file.write_bytes(raw)

    def backups(self):
        return sorted((self.folder / "backups").glob("*.txt"))

    def test_loading_or_clearing_does_not_create_files(self):
        self.assertEqual(self.store.load(ID), {})
        self.store.save(ID, RECEIVE + "0", "1abc", "  ")
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_missing_folder_is_an_error_and_not_an_empty_wallet(self):
        self.folder.rmdir()
        with self.assertRaises(NotesFileError):
            self.store.load(ID)
        with self.assertRaises(NotesFileError):
            self.store.save(ID, RECEIVE + "0", "1abc", "one")
        self.assertFalse(self.folder.exists())

    def test_saves_one_line_per_note(self):
        self.store.save(ID, RECEIVE + "0", "1abc", "Caf\u00e9 deposit, main")
        self.assertEqual(self.file.read_bytes().decode("utf-8"),
                         "m/44'/0'/0'/0/0\t1abc\tCaf\u00e9 deposit, main\n")
        self.assertEqual(self.store.load(ID),
                         {(RECEIVE + "0", "1abc"): "Caf\u00e9 deposit, main"})

    def test_blank_address_is_told_apart_by_path(self):
        eos, fio = "m/44'/194'/0'/0/0", "m/44'/235'/0'/0/0"
        self.store.save(ID, fio, "", "fio")
        self.store.save(ID, eos, "", "eos")
        self.store.save(ID, RECEIVE + "0", "1abc", "btc")
        self.assertEqual(self.file.read_text("utf-8"),
                         RECEIVE + "0\t1abc\tbtc\n"
                         + eos + "\t\teos\n" + fio + "\t\tfio\n")
        self.store.save(ID, eos, "", "")
        self.assertEqual(self.store.load(ID), {
            (RECEIVE + "0", "1abc"): "btc", (fio, ""): "fio"})

    def test_sorts_paths_by_number_then_address(self):
        for path, address in [
                ("m/84'/0'/0'/0/0", "a"), (RECEIVE + "10", "a"),
                (RECEIVE + "2", "b"), (RECEIVE + "2", "a"),
                ("m/44'/0'/0'/1/0", "a"), ("m/44'/0'/0'/0", "a"),
                (RECEIVE + "2'", "a")]:
            self.store.save(ID, path, address, "note")
        lines = self.file.read_text("utf-8").splitlines()
        self.assertEqual([line.split("\t")[:2] for line in lines], [
            ["m/44'/0'/0'/0", "a"], [RECEIVE + "2", "a"], [RECEIVE + "2", "b"],
            [RECEIVE + "2'", "a"], [RECEIVE + "10", "a"],
            ["m/44'/0'/0'/1/0", "a"], ["m/84'/0'/0'/0/0", "a"]])

    def test_blank_note_removes_the_line(self):
        self.store.save(ID, RECEIVE + "0", "1abc", "one")
        self.store.save(ID, RECEIVE + "1", "1def", "two")
        self.store.save(ID, RECEIVE + "0", "1abc", "")
        self.assertEqual(self.store.load(ID), {(RECEIVE + "1", "1def"): "two"})

    def test_line_breaks_and_tabs_cannot_add_lines(self):
        self.store.save(ID, RECEIVE + "0", "1abc", "a\tb\r\nc\u2028d")
        self.assertEqual(self.file.read_text("utf-8"),
                         RECEIVE + "0\t1abc\ta b c d\n")

    def test_wallets_have_separate_files(self):
        self.store.save(ID, RECEIVE + "0", "1abc", "one")
        self.assertEqual(self.store.load(OTHER_ID), {})

    def test_keeps_edits_made_in_a_text_editor(self):
        self.store.save(ID, RECEIVE + "0", "1abc", "one")
        self.write(b"\xef\xbb\xbfm/0\t1abc\tedited\r\n\r\nm/1\t1def\r\n")
        self.store.save(ID, "m/2", "1ghi", "new")
        self.assertEqual(self.store.load(ID), {
            ("m/0", "1abc"): "edited", ("m/1", "1def"): "",
            ("m/2", "1ghi"): "new"})

    def test_unreadable_file_is_backed_up_and_left_alone(self):
        for raw in [b"my own text\n", b"m/0\t1abc\ta\nm/0\t1abc\tb\n",
                    b"m/0\t1abc\t\xff\xfe\n"]:
            self.write(raw)
            with self.assertRaises(NotesFileError):
                self.store.load(ID)
            with self.assertRaises(NotesFileError):
                self.store.save(ID, "m/2", "1ghi", "new")
            self.assertEqual(self.file.read_bytes(), raw)
            self.assertEqual(self.backups()[-1].read_bytes(), raw)

    def test_backs_up_only_when_the_file_changed(self):
        self.store.save(ID, "m/0", "1abc", "one")
        self.store.load(ID)
        self.store.load(ID)
        self.assertEqual(len(self.backups()), 1)
        self.store.save(ID, "m/0", "1abc", "two")
        self.assertIn(b"one", self.backups()[-1].read_bytes())
        self.store.load(ID)
        self.assertEqual(len(self.backups()), 2)

    def test_keeps_the_latest_backups_of_each_wallet(self):
        self.store.save(OTHER_ID, "m/0", "1abc", "other")
        self.store.load(OTHER_ID)
        for i in range(notes_server.MAX_BACKUPS + 5):
            self.store.save(ID, "m/0", "1abc", "version %d" % i)
            self.store.load(ID)
        kept = [f.read_text("utf-8") for f in self.backups() if ID in f.name]
        self.assertEqual(len(kept), notes_server.MAX_BACKUPS)
        self.assertIn("version 5\n", kept[0])
        self.assertIn("version 34\n", kept[-1])
        self.assertEqual(len(self.backups()), notes_server.MAX_BACKUPS + 1)


class ServerTest(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "notes"
        self.folder.mkdir()
        self.server = NotesServer(0, self.folder)
        self.port = self.server.server_address[1]
        thread = threading.Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        original = notes_server.Handler.log_message
        notes_server.Handler.log_message = lambda *args: None
        self.addCleanup(
            setattr, notes_server.Handler, "log_message", original)

    def request(self, method, path, data=None, headers=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        sent = {"X-Address-Notes": "1"}
        sent.update(headers or {})
        sent = {name: value for name, value in sent.items() if value}
        body = None if data is None else json.dumps(data)
        connection.request(method, path, body, sent)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        return response.status, raw

    def note(self, **changes):
        return dict({"path": "m/0", "address": "1abc", "note": "one"},
                    **changes)

    def test_saves_and_loads(self):
        url = "/api/notes/" + ID
        self.assertEqual(self.request("GET", "/api/notes")[0], 200)
        self.assertEqual(self.request("PUT", url, self.note())[0], 200)
        status, raw = self.request("GET", url)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["notes"], [self.note()])

    def test_saves_and_loads_a_blank_address(self):
        url = "/api/notes/" + ID
        note = self.note(path="m/44'/194'/0'/0/0", address="")
        self.assertEqual(self.request("PUT", url, note)[0], 200)
        self.assertEqual(json.loads(self.request("GET", url)[1])["notes"],
                         [note])

    def test_lists_the_files_used_for_the_wallet(self):
        def files(method, wallet_id, data=None):
            raw = self.request(method, "/api/notes/" + wallet_id, data)[1]
            return json.loads(raw)["files"]

        file = self.folder / ("address-notes-%s.txt" % ID)
        notes = {"use": "notes", "name": str(file)}
        self.assertEqual(files("GET", ID), [])
        self.assertEqual(files("PUT", ID, self.note()), [notes])
        for text in ["two", "three"]:
            listed = files("GET", ID)
            latest = max((self.folder / "backups").iterdir())
            self.assertEqual(
                listed, [notes, {"use": "backup", "name": str(latest)}])
            files("PUT", ID, self.note(note=text))
        self.assertEqual(files("GET", OTHER_ID), [])

    def test_serves_the_page_but_not_the_notes(self):
        self.request("PUT", "/api/notes/" + ID, self.note())
        self.assertIn(b"Mnemonic Code", self.request("GET", "/")[1])
        for path in ["/notes/", "/../notes/address-notes-%s.txt" % ID,
                     "/notes_server.py", "/%2e%2e/notes_server.py"]:
            self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_refuses_other_web_sites(self):
        url = "/api/notes/" + ID
        for headers in [{"Origin": "https://example.com"}, {"Origin": "null"},
                        {"Host": "example.com:%d" % self.port},
                        {"X-Address-Notes": None}]:
            for method, data in [("GET", None), ("PUT", self.note())]:
                status = self.request(method, url, data, headers)[0]
                self.assertEqual(status, 403, headers)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_refuses_invalid_requests(self):
        for name in ["", "../../x", ID + "0", ID.upper(), "..%2f" + ID, "x" * 16]:
            status = self.request("PUT", "/api/notes/" + name, self.note())[0]
            self.assertEqual(status, 404, name)
        self.assertEqual(self.request("PUT", "/index.html", self.note())[0], 404)
        for data in [[], {}, self.note(path="x"), self.note(path="m/0\t1"),
                     self.note(address="a b"), self.note(address=None),
                     self.note(note=None), self.note(note=5),
                     self.note(note="\ud800"), self.note(note="x" * 1001)]:
            status = self.request("PUT", "/api/notes/" + ID, data)[0]
            self.assertEqual(status, 400, data)
        self.assertEqual(self.request(
            "PUT", "/api/notes/" + ID, self.note(note="x" * 70000))[0], 413)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_reports_an_unreadable_file(self):
        (self.folder / ("address-notes-%s.txt" % ID)).write_bytes(b"text\n")
        status, raw = self.request("GET", "/api/notes/" + ID)
        self.assertEqual(status, 409)
        self.assertIn("line 1", json.loads(raw)["error"])

    def test_refuses_a_port_that_is_in_use(self):
        with self.assertRaises(OSError):
            NotesServer(self.port, self.folder)

    def test_does_not_start_if_the_chosen_folder_is_missing(self):
        missing = self.folder / "missing"
        result = subprocess.run(
            [sys.executable, notes_server.__file__, "--port", str(self.port),
             "--notes-dir", str(missing)],
            capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Cannot find the notes folder", result.stderr)
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
