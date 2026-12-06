"""C2.4 forked_from writer/verifier. Synthetic; no network; original WAL immutable; no commit."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from cassetteagent.fork import ForkedReplayer, ForkedFrom
from cassetteagent.forked_from import (
    read_sidecar,
    SIDECAR_NAME,
    add_forked_from_in_band,
    read_sidecar,
    verify_forked_from,
    write_forked_from,
)
from cassetteagent.proxy import _EventWalWriter


def build_wal(path: str) -> None:
    w = _EventWalWriter(path, run_id="r", assign_step=True)
    s = w.write_request(kind="http", method="GET", url="https://x/a", event_id="e0")
    w.write_response(parent_seq=s, kind="http", status=200, body=b"a", event_id="e0")
    w.close()


class ForkedFromTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        self.wal = os.path.join(self.dir, "run.wal")
        build_wal(self.wal)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_sidecar_and_in_band_and_verify(self) -> None:
        fr = ForkedReplayer(self.wal, at=1)
        src_before = Path(self.wal).read_bytes()
        out = os.path.join(self.dir, "child")
        sidecar = write_forked_from(fr.forked_from, out)
        self.assertEqual(os.path.basename(sidecar), SIDECAR_NAME)
        with open(sidecar, encoding="utf-8") as fh:
            d = json.load(fh)
        self.assertEqual(d["wal_sha256"], fr.wal_sha256)
        self.assertEqual(d["step"], 1)
        self.assertTrue(verify_forked_from(fr.forked_from, self.wal))
        self.assertFalse(verify_forked_from(fr.forked_from, self.wal + ".x" if False else self.wal) is False)  # true
        # original source untouched
        self.assertEqual(Path(self.wal).read_bytes(), src_before)
        # in-band on a CHILD copy; original not touched
        child = os.path.join(out, "child.wal")
        with open(child, "wb") as fh:
            fh.write(src_before)
        add_forked_from_in_band(child, fr.forked_from)
        self.assertEqual(Path(self.wal).read_bytes(), src_before)
        first_req = json.loads(Path(child).read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(first_req["forked_from"]["wal_sha256"], fr.wal_sha256)
        self.assertEqual(first_req["forked_from"]["step"], 1)


if __name__ == "__main__":
    unittest.main()

class C241HardenedTests(unittest.TestCase):
    def setUp(self):
        self._tmp=tempfile.TemporaryDirectory(); self.dir=self._tmp.name
        self.wal=os.path.join(self.dir,"run.wal"); build_wal(self.wal)
    def tearDown(self): self._tmp.cleanup()
    def test_atomic_sidecar_read_sidecar_roundtrip(self):
        fr=ForkedReplayer(self.wal,at=1); out=os.path.join(self.dir,"c"); write_forked_from(fr.forked_from,out)
        d=read_sidecar(out); self.assertEqual(d["wal_sha256"],fr.wal_sha256); self.assertEqual(d["step"],1)
        self.assertEqual(read_sidecar(os.path.join(out,"fork.wal.forked_from.json")),d)
        self.assertFalse([x for x in os.listdir(out) if x.startswith(".forked_from-")])
    def test_original_wal_not_modifiable(self):
        fr=ForkedReplayer(self.wal,at=1); before=Path(self.wal).read_bytes()
        with self.assertRaises(ValueError):
            add_forked_from_in_band(self.wal, fr.forked_from, original_wal=self.wal)
        self.assertEqual(Path(self.wal).read_bytes(), before)
    def test_duplicate_insertion_rejected(self):
        fr=ForkedReplayer(self.wal,at=1); child=os.path.join(self.dir,"child.wal"); Path(child).write_bytes(Path(self.wal).read_bytes())
        add_forked_from_in_band(child, fr.forked_from, original_wal=self.wal)
        with self.assertRaises(ValueError): add_forked_from_in_band(child, fr.forked_from, original_wal=self.wal)
    def test_read_sidecar_malformed(self):
        out=os.path.join(self.dir,"m"); os.makedirs(out); p=os.path.join(out,"fork.wal.forked_from.json")
        Path(p).write_text('{"wal_sha256":"x","step":0}', encoding="utf-8")
        with self.assertRaises(ValueError): read_sidecar(out)
