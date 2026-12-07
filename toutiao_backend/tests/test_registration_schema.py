"""Registration does not require phone; fresh schemas must match that contract."""
import unittest
from models.users import User
from schemas.users import UserRequest

class RegistrationSchemaTests(unittest.TestCase):
    def test_phone_is_optional_and_unique(self):
        self.assertTrue(User.__table__.c.phone.nullable)
        self.assertTrue(User.__table__.c.phone.unique)
        self.assertEqual(UserRequest(username='test',password='password').username,'test')
