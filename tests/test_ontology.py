
import unittest
from scalvs_metatron.ontology import OntologyRegistry

class TestOntologyRegistry(unittest.TestCase):
    def test_registry(self):
        reg = OntologyRegistry()
        bot_id = reg.register_object("BotSession", {"name": "test_bot"})
        user_id = reg.register_object("User", {"username": "user1"})
        reg.register_link(bot_id, user_id, "belongs_to")
        
        self.assertEqual(len(reg.objects), 2)
        self.assertEqual(len(reg.links), 1)

if __name__ == '__main__':
    unittest.main()
