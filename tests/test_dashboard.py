"""C5 dashboard. Synthetic; no external."""
from __future__ import annotations
import unittest
from cassetteagent.dashboard import render_pr_comment, render_trace_html, render_trace_markdown
from cassetteagent.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord


def mk(seq=0, url="https://x", status=200, headers=None, err=None, ms=1.0, has_response=True):
    req=WalRequestRecord(seq=0,ts="t",run_id="r",kind="http",step=None,request=WalRequest(method="GET",url=url,headers=headers or {},body=None,body_encoding="utf-8",body_sha256=None))
    if not has_response:
        return WalCall(request=req,response=None)
    rec=WalResponseRecord(seq=1,ts="t",run_id="r",kind="http",parent_seq=0,response=WalResponse(status=status,headers={},body="ok",body_encoding="utf-8",body_sha256=None),duration_ms=ms,error=err,step=None)
    return WalCall(request=req,response=rec)

class DashTests(unittest.TestCase):
    def test_views_and_redaction_and_pr(self):
        c=mk(headers={"Authorization":"Bearer secret","x":"1"})
        md=render_trace_markdown([c]); h=render_trace_html([c]); pr=render_pr_comment([c])
        self.assertIn("https://x",md); self.assertIn("<table",h); self.assertIn("CassetteAgent",pr)
        self.assertNotIn("Bearer secret",h); self.assertNotIn("Bearer secret",md)
        self.assertIn("no zero-duplicate", render_pr_comment({"original":50,"shrunk":2,"dropped_incomplete":0,"out_wal":"x.wal"}))
    def test_html_escape(self):
        c=mk(url="https://x/<script>"); self.assertNotIn("<script>",render_trace_html([c]))
    def test_summary_counts(self):
        from cassetteagent.wal import WalError
        calls=[mk(status=200,ms=10.0), mk(status=503,err=WalError(type="boom",message="x"),ms=20.0), mk(has_response=False)]
        md=render_trace_markdown(calls); h=render_trace_html(calls)
        for text in (md,h):
            self.assertIn("Summary",text); self.assertIn("entries: 3",text); self.assertIn("status 200: 1",text)
            self.assertIn("status 503: 1",text); self.assertIn("incomplete: 1",text); self.assertIn("errors: 1",text)
            self.assertIn("total_duration_ms: 30.0",text)
        self.assertNotIn("boom",md); self.assertNotIn("boom",h)
    def test_summary_empty(self):
        md=render_trace_markdown([]); self.assertIn("entries: 0",md); self.assertIn("incomplete: 0",md)
        self.assertIn("entries: 0",render_trace_html([]))

if __name__=="__main__": unittest.main()
