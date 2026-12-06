"""C5 dashboard. Synthetic; no external."""
from __future__ import annotations
import unittest
from agentcassette.dashboard import render_pr_comment, render_trace_html, render_trace_markdown
from agentcassette.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord


def mk(seq=0, url="https://x", status=200, headers=None):
    req=WalRequestRecord(seq=0,ts="t",run_id="r",kind="http",step=None,request=WalRequest(method="GET",url=url,headers=headers or {},body=None,body_encoding="utf-8",body_sha256=None))
    rec=WalResponseRecord(seq=1,ts="t",run_id="r",kind="http",parent_seq=0,response=WalResponse(status=status,headers={},body="ok",body_encoding="utf-8",body_sha256=None),duration_ms=1.0,error=None,step=None)
    return WalCall(request=req,response=rec)

class DashTests(unittest.TestCase):
    def test_views_and_redaction_and_pr(self):
        c=mk(headers={"Authorization":"Bearer secret","x":"1"})
        md=render_trace_markdown([c]); h=render_trace_html([c]); pr=render_pr_comment([c])
        self.assertIn("https://x",md); self.assertIn("<table",h); self.assertIn("AgentCassette",pr)
        self.assertNotIn("Bearer secret",h); self.assertNotIn("Bearer secret",md)
        self.assertIn("no zero-duplicate", render_pr_comment({"original":50,"shrunk":2,"dropped_incomplete":0,"out_wal":"x.wal"}))
    def test_html_escape(self):
        c=mk(url="https://x/<script>"); self.assertNotIn("<script>",render_trace_html([c]))

if __name__=="__main__": unittest.main()
