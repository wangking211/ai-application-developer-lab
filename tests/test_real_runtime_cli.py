"""Opt-in real pinned npm distributions, no authentication/model requests.

Validate installed launcher, version and actual CLI command help inside the
same process scope used for tasks. Provider-backed tasks require separate
authorized credentials and are intentionally not inferred from this smoke.
"""
import os
from pathlib import Path
import tempfile
import unittest

from lab_app.agent.runtime_launch import resolve_launch,probe_launch,verify_launch
from lab_app.agent.process_scope import spawn_scope,execute_scope

ROOT=os.getenv("LAB_RUNTIME_NPM_ROOT")
VERSIONS={"codex":("0.77.0","@openai/codex","exec","--json"),
          "opencode":("1.15.4","opencode-ai","run","--format")}


@unittest.skipUnless(ROOT,"real CLI requires explicitly prepared npm packages")
class RealRuntimeCLITests(unittest.TestCase):
    def check(self,runtime):
        version,package,command,flag=VERSIONS[runtime]
        base=Path(ROOT).resolve()
        root=base/"node_modules"/Path(package)
        wrapper=base/"node_modules"/".bin"/(runtime+(".cmd" if os.name=="nt" else ""))
        launch=resolve_launch(runtime,str(wrapper))
        explicit=resolve_launch(runtime,runtime,npm_package_root=str(root))
        self.assertEqual(launch,explicit)
        self.assertIn(launch.kind,("npm_native","npm_node"))
        self.assertEqual(probe_launch(launch,timeout_seconds=25),
                         {"status":"detected","version":version})
        if os.name=="nt":
            self.assertTrue(launch.argv_prefix[0].lower().endswith(".exe"))
        with tempfile.TemporaryDirectory(prefix="lab005-cli-help-") as home:
            env={"PATH":os.environ.get("PATH",os.defpath),"HOME":home,"USERPROFILE":home,
                 "APPDATA":home,"LOCALAPPDATA":home,"TMP":home,"TEMP":home,"TMPDIR":home,
                 "XDG_CONFIG_HOME":home,"XDG_DATA_HOME":home,"XDG_CACHE_HOME":home,
                 "XDG_STATE_HOME":home,"CODEX_HOME":home,"NO_COLOR":"1",
                 "OPENCODE_DISABLE_AUTOUPDATE":"true","OPENCODE_DISABLE_TELEMETRY":"true"}
            result=execute_scope(spawn_scope([*launch.argv_prefix,command,"--help"],cwd=home,env=env),
                kind="runtime_cli_help",timeout=25,max_output=128*1024,success_status="succeeded",
                cancelled=lambda:False)
        self.assertEqual(result["status"],"succeeded",result)
        self.assertIn(flag,result["output"])
        self.assertTrue(result["root_exit_observed"])
        self.assertTrue(result["contained_scope_empty_observed"])
        self.assertTrue(result["output_stream_closed"])
        self.assertFalse(result["scope_had_residual_processes"])
        print(f"verified {runtime} {version}: {launch.kind}; {command} --help (no model call)")

    def test_real_codex_distribution(self):self.check("codex")
    def test_real_opencode_distribution(self):self.check("opencode")


if __name__=="__main__":unittest.main()
