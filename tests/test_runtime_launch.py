"""Cross-platform runtime entry fixtures (real Node and native process scope)."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from lab_app.agent.runtime_launch import resolve_launch,probe_launch,verify_launch,RuntimeLaunchError,normalize_version
from lab_app.agent.runtime_discovery import discover_runtime
from lab_app.agent.coding_agent import AgentCommandConfig,CodingAgentRunner,_SecretStream

NODE=shutil.which("node")


@unittest.skipUnless(NODE,"Node.js is required for npm entry fixtures")
class RuntimeLaunchTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.prefix=self.root/"npm install"
        self.pkg=self.prefix/"node_modules"/"@openai"/"codex"
        (self.pkg/"bin").mkdir(parents=True)
        self.entry=self.pkg/"bin"/"codex.js"
        self.manifest=self.pkg/"package.json"
        self.manifest.write_text(json.dumps({"name":"@openai/codex","version":"0.77.0",
                                             "bin":{"codex":"bin/codex.js"}}),encoding="utf-8")
        self.entry.write_text("""
const fs=require('fs');
const args=process.argv.slice(2);
if(args[0]=='--version') {
  if(process.env.LAB_RUNTIME_SECRET) { console.error('credential inherited'); process.exit(8); }
  console.log('codex-cli 0.77.0');
} else {
  console.log(JSON.stringify({args,home:process.env.HOME,cwd:process.cwd()}));
  if(process.env.LAB_RUNTIME_SECRET) process.stdout.write(process.env.LAB_RUNTIME_SECRET+'\\n');
}
""",encoding="utf-8")
        self.wrapper=self.prefix/"codex.cmd"
        # Deliberately nonfunctional wrapper: resolution must not execute or parse it.
        self.wrapper.write_text("@echo off\r\nexit /b 97\r\n",encoding="utf-8")
        self.wrapper.chmod(0o755)
        self.ws=self.root/"worktree";self.ws.mkdir()
        self.manager=SimpleNamespace(root=self.ws,_workspace=lambda *_:SimpleNamespace(
            worktree_path=str(self.ws),status="active"))
        self.config=AgentCommandConfig("codex",str(self.wrapper),("exec","--","{prompt}"),
            expected_version="0.77.0",extra_env={"LAB_RUNTIME_SECRET":"secret-fixture-unique"},
            secret_env_names=("LAB_RUNTIME_SECRET",),node_executable=NODE)

    def test_standard_npm_wrapper_resolves_manifest_without_shell(self):
        launch=resolve_launch("codex",str(self.wrapper),node_executable=NODE)
        self.assertEqual(launch.kind,"npm_node")
        self.assertEqual(Path(launch.entry),self.entry)
        self.assertEqual(launch.argv_prefix[1],str(self.entry))
        with patch.dict(os.environ,{"LAB_RUNTIME_SECRET":"must-not-enter-probe"}):
            result=probe_launch(launch)
        self.assertEqual(result,{"status":"detected","version":"0.77.0"})
        self.assertEqual(verify_launch(launch,"0.77.0"),"0.77.0")
        with self.assertRaises(RuntimeLaunchError):
            verify_launch(launch,"0.77.1")

    def test_npm_local_bin_wrapper_and_explicit_package_root(self):
        local=self.prefix/"node_modules"/".bin";local.mkdir()
        wrapper=local/"codex.cmd";wrapper.write_text("exit /b 97",encoding="utf-8");wrapper.chmod(0o755)
        first=resolve_launch("codex",str(wrapper),node_executable=NODE)
        second=resolve_launch("codex","not-on-path",npm_package_root=str(self.pkg),node_executable=NODE)
        self.assertEqual(first,second)

    def test_prompt_boundary_and_secret_redaction_in_real_node_process(self):
        runner=CodingAgentRunner(self.manager,[self.config])
        prompt='--dangerous & echo "not shell"; %PATH% $(echo injected) 中文\nsecond line'
        evidence=[];chunks=[]
        result=runner.run(agent_id="codex",workspace_id="ws",tenant_id="tenant",
            prompt=prompt,execution_id="a"*32,on_output=chunks.append,
            process_observer=lambda event,payload:evidence.append((event,payload)))
        self.assertEqual(result["status"],"succeeded")
        parsed=json.loads(result["output"].splitlines()[0])
        self.assertEqual(parsed["args"],["exec","--",prompt])
        self.assertEqual(Path(parsed["cwd"]).resolve(),self.ws)
        self.assertFalse(Path(parsed["home"]).resolve().is_relative_to(self.ws))
        self.assertNotIn("secret-fixture-unique",result["output"])
        self.assertNotIn("secret-fixture-unique","".join(chunks))
        self.assertIn("[REDACTED]",result["output"])
        self.assertEqual(result["runtime_version_verified"],"0.77.0")
        self.assertEqual(result["runtime_launch_kind"],"npm_node")
        self.assertEqual([e for e,_ in evidence],["process_root_spawned","process_root_exited"])

    def test_runtime_entry_drift_blocks_task_before_spawn(self):
        runner=CodingAgentRunner(self.manager,[self.config])
        self.entry.write_text(self.entry.read_text()+"\n// changed",encoding="utf-8")
        with patch("lab_app.agent.coding_agent.spawn_scope") as spawn:
            with self.assertRaises(RuntimeLaunchError):
                runner.run(agent_id="codex",workspace_id="ws",tenant_id="tenant",prompt="fixture")
        spawn.assert_not_called()

    def test_probe_rejects_manifest_escape_wrong_package_and_shell_wrapper(self):
        bad=self.root/"outside.js";bad.write_text("console.log('codex-cli 0.77.0')",encoding="utf-8")
        for raw in ({"name":"wrong","version":"0.77.0","bin":{"codex":"bin/codex.js"}},
                    {"name":"@openai/codex","version":"0.77.0","bin":{"codex":str(bad)}}):
            self.manifest.write_text(json.dumps(raw),encoding="utf-8")
            with self.assertRaises(RuntimeLaunchError):
                resolve_launch("codex",str(self.wrapper),node_executable=NODE)
        bat=self.prefix/"other.bat";bat.write_text("exit /b 0");bat.chmod(0o755)
        with self.assertRaises(RuntimeLaunchError):
            resolve_launch("codex",str(bat))

    def test_probe_never_exposes_arbitrary_version_output(self):
        self.entry.write_text("console.log('environment value possibly secret')",encoding="utf-8")
        result=discover_runtime("codex",executable=str(self.wrapper),node_executable=NODE).to_dict()
        self.assertEqual(result["status"],"version_unrecognized")
        self.assertIsNone(result["version"])
        self.assertNotIn("possibly secret",json.dumps(result))

    def test_required_version_and_option_separator(self):
        with self.assertRaises(ValueError):
            AgentCommandConfig("codex",str(self.wrapper),("exec","{prompt}"),
                               expected_version="0.77.0").resolve()
        with self.assertRaises(RuntimeLaunchError):
            CodingAgentRunner(self.manager,[AgentCommandConfig("codex",str(self.wrapper),
                ("exec","--","{prompt}"),expected_version="9.9.9",node_executable=NODE)])


class RuntimeHelpersTests(unittest.TestCase):
    def test_exact_secret_crosses_output_chunks(self):
        emitted=[]
        redactor=_SecretStream(["abcdef","1234"],emitted.append)
        for piece in ("out a","bc","de","f 12","34 end"):redactor.feed(piece)
        redactor.feed("",final=True)
        self.assertEqual("".join(emitted),"out [REDACTED] [REDACTED] end")

    def test_version_recognition(self):
        self.assertEqual(normalize_version("codex","codex-cli 0.77.0"),"0.77.0")
        self.assertEqual(normalize_version("opencode","1.15.4"),"1.15.4")
        self.assertIsNone(normalize_version("codex","warning\ncodex-cli 0.77.0"))

    def test_native_launch_path_is_resolved(self):
        launch=resolve_launch("fixture",sys.executable)
        self.assertEqual(launch.argv_prefix,(str(Path(sys.executable).resolve()),))


if __name__=="__main__":unittest.main()
