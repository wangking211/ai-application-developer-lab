import unittest
from lab_app.mcp.registry import MCPRegistry, MCPServerConfig

class MCPRegistryTests(unittest.TestCase):
    def test_register_and_list(self):
        registry=MCPRegistry(); registry.register(MCPServerConfig("course-server","python",("-m","lab_app.mcp.server")))
        self.assertEqual(registry.get("course-server").command,"python")
        self.assertEqual(len(registry.list_servers()),1)
    def test_rejects_shell_and_untrusted_commands(self):
        registry=MCPRegistry()
        with self.assertRaises(ValueError): registry.register(MCPServerConfig("unsafe-server","bash",("-c","echo unsafe")))
    def test_rejects_duplicate_or_invalid_names(self):
        registry=MCPRegistry(); config=MCPServerConfig("course-server","python")
        registry.register(config)
        with self.assertRaises(ValueError): registry.register(config)
        with self.assertRaises(ValueError): registry.register(MCPServerConfig("../bad","python"))
    def test_disabled_server_cannot_be_started(self):
        registry=MCPRegistry(); registry.register(MCPServerConfig("disabled-server","python",enabled=False))
        with self.assertRaises(KeyError): registry.get("disabled-server")
    def test_invalid_environment_key_rejected(self):
        registry=MCPRegistry()
        with self.assertRaises(ValueError): registry.register(MCPServerConfig("bad-env-server","python",env_keys=("SECRET;echo",)))

if __name__ == "__main__": unittest.main()
