"""Serve the BIP39 tool on this computer and store address notes as text files.

Usage: python notes_server.py [--port 8000] [--notes-dir FOLDER]

Notes are kept in the notes folder next to this file, unless --notes-dir gives
another existing folder.

Each wallet has its own file, address-notes-<id>.txt, with one note per line:
path, address and note, separated by tabs. The page derives <id> from the root
key and sends only the id, paths, addresses and notes. It never sends the
mnemonic, seed or any private key.
"""

import argparse
import json
import os
import re
import socket
import sys
import threading
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API = "/api/notes"
MAX_BACKUPS = 30
MAX_BODY = 64 * 1024
MAX_NOTE = 1000

WALLET_ID = re.compile(r"[0-9a-f]{16}")
PATH = re.compile(r"m(?:/[0-9]{1,10}'?)+")
# EOS and FIO have account names instead, so their addresses are blank
ADDRESS = re.compile(r"[\x21-\x7e]{0,200}")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")


class NotesFileError(Exception):
    """The notes cannot be read, so they must not be overwritten."""


def path_sort_key(path):
    """Compare paths number by number, so index 2 comes before index 10."""
    return [(int(part.rstrip("'")), part.endswith("'"))
            for part in path.split("/")[1:]]


def parse_notes(raw, name):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise NotesFileError("%s is not UTF-8 text" % name)
    notes = {}
    for number, line in enumerate(text.split("\n"), 1):
        line = line.rstrip("\r")
        if not line.strip():
            continue
        fields = line.split("\t", 2)
        if (len(fields) < 2 or not PATH.fullmatch(fields[0])
                or not ADDRESS.fullmatch(fields[1])):
            raise NotesFileError(
                "%s line %d is not a path, address and note separated by tabs"
                % (name, number))
        key = (fields[0], fields[1])
        if key in notes:
            raise NotesFileError(
                "%s line %d repeats an earlier path and address"
                % (name, number))
        notes[key] = fields[2] if len(fields) == 3 else ""
    return notes


def format_notes(notes):
    keys = sorted(notes, key=lambda key: (path_sort_key(key[0]), key[1]))
    lines = ["%s\t%s\t%s\n" % (path, address, notes[path, address])
             for path, address in keys]
    return "".join(lines).encode("utf-8")


def check_folder(folder):
    if not folder.is_dir():
        raise NotesFileError("Cannot find the notes folder %s" % folder)


class NotesStore:

    def __init__(self, directory):
        self.directory = Path(directory)
        self.backups = self.directory / "backups"
        self.lock = threading.Lock()

    def load(self, wallet_id):
        """Back up the wallet's file, then return its notes."""
        with self.lock:
            self._back_up(wallet_id)
            return self._read(wallet_id)

    def save(self, wallet_id, path, address, note):
        """Set one note, or remove it if it is blank."""
        note = CONTROL_CHARACTERS.sub(" ", note).strip()
        with self.lock:
            # Read again so edits from other tabs or a text editor are kept
            notes = self._read(wallet_id)
            before = dict(notes)
            if note:
                notes[path, address] = note
            else:
                notes.pop((path, address), None)
            if notes != before:
                self._write(self._file(wallet_id), format_notes(notes))

    def files(self, wallet_id):
        """List the files used for this wallet: its notes and latest backup."""
        with self.lock:
            files = [("notes", self._file(wallet_id))]
            files += [("backup", file)
                      for file in self._list_backups(wallet_id)[-1:]]
            return [(use, file) for use, file in files if file.exists()]

    def _file(self, wallet_id):
        return self.directory / ("address-notes-%s.txt" % wallet_id)

    def _read(self, wallet_id):
        file = self._file(wallet_id)
        try:
            raw = file.read_bytes()
        except FileNotFoundError:
            # A missing folder, such as on an unplugged drive, is not a new wallet
            check_folder(self.directory)
            return {}
        return parse_notes(raw, file.name)

    def _write(self, file, raw):
        # Replace the file in one step, so a crash cannot leave half a file
        file.parent.mkdir(exist_ok=True)
        temporary = file.with_name(file.name + ".tmp")
        with open(temporary, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, file)

    def _list_backups(self, wallet_id):
        return sorted(self.backups.glob("address-notes-%s-*.txt" % wallet_id))

    def _back_up(self, wallet_id):
        try:
            raw = self._file(wallet_id).read_bytes()
        except FileNotFoundError:
            return
        existing = self._list_backups(wallet_id)
        if existing and existing[-1].read_bytes() == raw:
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        name = "address-notes-%s-%s.txt" % (wallet_id, stamp)
        self._write(self.backups / name, raw)
        for old in existing[:-(MAX_BACKUPS - 1)]:
            old.unlink()


class RequestError(Exception):

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Handler(SimpleHTTPRequestHandler):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "src"), **kwargs)

    def do_GET(self):
        if self._is_api():
            self._answer(self._load)
        else:
            super().do_GET()

    def do_PUT(self):
        self._answer(self._save)

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _is_api(self):
        return self.path == API or self.path.startswith(API + "/")

    def _answer(self, action):
        try:
            # Read the body first, or the browser may miss an error response
            body = self._read_body()
            self._check_sender()
            status, answer = 200, action(body)
        except RequestError as error:
            status, answer = error.status, {"error": str(error)}
        except NotesFileError as error:
            status, answer = 409, {"error": str(error)}
        except OSError as error:
            status, answer = 500, {"error": "Cannot use the notes file: %s"
                                            % (error.strerror or error)}
        raw = json.dumps(answer).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _check_sender(self):
        """Refuse requests that other web sites make through the browser."""
        port = self.server.server_address[1]
        hosts = ["localhost:%d" % port, "127.0.0.1:%d" % port]
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in hosts:
            raise RequestError(403, "Unexpected host")
        if origin is not None and origin not in ["http://" + h for h in hosts]:
            raise RequestError(403, "Unexpected origin")
        if self.headers.get("X-Address-Notes") != "1":
            raise RequestError(403, "Missing X-Address-Notes header")

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            raise RequestError(400, "Invalid Content-Length")
        if not 0 <= length <= MAX_BODY:
            raise RequestError(413, "Request is too large")
        return self.rfile.read(length)

    def _wallet_id(self):
        wallet_id = self.path[len(API) + 1:]
        if not self._is_api() or not WALLET_ID.fullmatch(wallet_id):
            raise RequestError(404, "Unknown address")
        return wallet_id

    def _load(self, body):
        if self.path == API:
            return {"ready": True}
        wallet_id = self._wallet_id()
        notes = self.server.store.load(wallet_id)
        return {"notes": [{"path": path, "address": address, "note": note}
                          for (path, address), note in notes.items()],
                "files": self._list_files(wallet_id)}

    def _save(self, body):
        wallet_id = self._wallet_id()
        try:
            data = json.loads(body)
            path, address, note = data["path"], data["address"], data["note"]
            valid = (PATH.fullmatch(path) and ADDRESS.fullmatch(address)
                     and len(note) <= MAX_NOTE)
            note.encode("utf-8")
        except (ValueError, KeyError, TypeError, AttributeError):
            valid = False
        if not valid:
            raise RequestError(400, "Invalid path, address or note")
        self.server.store.save(wallet_id, path, address, note)
        return {"saved": True, "files": self._list_files(wallet_id)}

    def _list_files(self, wallet_id):
        return [{"use": use, "name": str(file)}
                for use, file in self.server.store.files(wallet_id)]


class NotesServer(ThreadingHTTPServer):

    # On Windows, address reuse lets two servers share a port without an error
    allow_reuse_address = os.name != "nt"

    def __init__(self, port, notes_dir):
        self.store = NotesStore(notes_dir)
        super().__init__(("127.0.0.1", port), Handler)

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(
                socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def is_port_in_use(port):
    """Find servers that Windows would let us share the port with."""
    try:
        socket.create_connection(("localhost", port), timeout=0.3).close()
        return True
    except OSError:
        return False


def main():
    parser = argparse.ArgumentParser(
        description="Serve the BIP39 tool and store address notes.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--notes-dir", metavar="FOLDER",
                        help="keep the notes in this existing folder")
    args = parser.parse_args()
    notes_dir = Path(args.notes_dir or ROOT / "notes").absolute()
    if not args.notes_dir:
        notes_dir.mkdir(exist_ok=True)
    try:
        check_folder(notes_dir)
    except NotesFileError as error:
        sys.exit(str(error))
    try:
        if is_port_in_use(args.port):
            raise OSError("another program is using it")
        server = NotesServer(args.port, notes_dir)
    except OSError as error:
        sys.exit("Cannot use port %d: %s\nStop the other program, "
                 "or choose another port with --port."
                 % (args.port, error.strerror or error))
    print("Open:  http://127.0.0.1:%d" % server.server_address[1])
    print("Notes: %s (plain text, not encrypted)" % notes_dir)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
