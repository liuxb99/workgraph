"""Native Git regression: no real producer or coordinator state is written."""
import hashlib, os, pathlib, subprocess, tempfile, unittest
from unittest.mock import patch
import evidence_integrity as e

class IntegrityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = pathlib.Path(tempfile.mkdtemp(prefix="agw-evidence-regression-"))
        def g(*args):
            return subprocess.check_output(["git","-C",str(cls.root),*args])
        cls.g = staticmethod(g)
        g("init","--quiet")
        g("config","user.email","regression@example.invalid")
        g("config","user.name","Regression")
        g("config","core.autocrlf","false")
        g("remote","add","origin","https://github.com/liuxb99/workgraph.git")
        (cls.root/"experiments").mkdir()
        cls.raw = '{"文字":"中文"}\r\n'.encode()
        (cls.root/"experiments"/"evidence.json").write_bytes(cls.raw)
        g("add",".")
        g("commit","-qm","fixture")
        cls.commit=g("rev-parse","HEAD").strip().decode()
        cls.want=hashlib.sha256(cls.raw).hexdigest()
        cls.clones={"liuxb99/workgraph":cls.root}
    def task(self):
        return {"task_id":"fixture","commit":self.commit,"evidence":{"source_repo":"liuxb99/workgraph","uri":"experiments/evidence.json","sha256":self.want}}
    def check(self,t=None,clones=None):
        return e.evidence_ok(t or self.task(),"git",self.clones if clones is None else clones)
    def test_raw_crlf_nonascii(self):
        self.assertTrue(self.check()[0])
    def test_universal_newline_not_a_match(self):
        t=self.task()
        t["evidence"]["sha256"]=hashlib.sha256(self.raw.replace(b"\r\n",b"\n")).hexdigest()
        ok,msg=self.check(t);self.assertFalse(ok);self.assertIn("MISMATCH",msg)
    def test_worktree_not_used(self):
        path=self.root/"experiments"/"evidence.json"
        path.write_bytes(b"not the committed blob")
        try: self.assertTrue(self.check()[0])
        finally: path.write_bytes(self.raw)
    def test_no_clone(self):
        ok,msg=self.check(clones={});self.assertFalse(ok);self.assertIn("未核驗",msg)
    def test_wrong_origin(self):
        t=self.task(); t["evidence"]["source_repo"]="liuxb99/AgentGoWork"
        ok,msg=self.check(t,{"liuxb99/agentgowork":self.root});self.assertFalse(ok);self.assertIn("origin",msg)
    def test_missing_commit(self):
        t=self.task(); t["commit"]="a"*40
        self.assertIn("未核驗",self.check(t)[1])
    def test_tree_not_blob(self):
        t=self.task(); t["evidence"]["uri"]="experiments"
        self.assertFalse(self.check(t)[0])
    def test_invalid_path(self):
        t=self.task();t["evidence"]["uri"]="../other"
        self.assertFalse(self.check(t)[0])
    def test_missing_source_unknown(self):
        t=self.task(); t["evidence"].pop("source_repo")
        self.assertFalse(self.check(t)[0])
    def test_exact_legacy_mapping(self):
        t=self.task();t["evidence"].pop("source_repo")
        with patch.dict(e.LEGACY_BINDINGS,{"fixture":["liuxb99/workgraph",self.commit,t["evidence"]["uri"],self.want]}):
            self.assertTrue(self.check(t)[0])
            t["evidence"]["sha256"]="b"*64
            self.assertIn("no exact legacy",self.check(t)[1])
if __name__=="__main__": unittest.main(verbosity=2)
