import unittest
from main import app


class MountTests(unittest.TestCase):
    def test_authenticated_ai_routes_mounted(self):
        paths=set(app.openapi()['paths'])
        self.assertIn('/api/v1/ai/models',paths)
        self.assertIn('/api/v1/ai/conversations',paths)
        self.assertIn('/api/v1/ai/requests/{request_id}',paths)
