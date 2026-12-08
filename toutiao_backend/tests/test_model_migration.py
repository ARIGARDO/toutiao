import hashlib
import json
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

from config.index_conf import IndexSettings, resolve_reranker_path
from routers.ai_v1 import models_list
from tests.test_llm_conf import settings, settings_data


class IndexMigrationTests(unittest.TestCase):
    def test_identity_unchanged_and_conflicts_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'model').write_bytes(b'example')
            manifest = root / 'manifest.json'
            manifest.write_text(json.dumps([{'model': 'BAAI/bge-large-zh-v1.5',
                'sha256': {'model': hashlib.sha256(b'example').hexdigest()}}]))
            data = {'version': 'v1', 'embedding_path': str(root), 'model_manifest': str(manifest)}
            old = IndexSettings.model_validate(data)
            new = IndexSettings.model_validate({**data, 'reranker_path': str(root / 'reranker')})
            self.assertEqual(old.identity(), new.identity())
            self.assertEqual(resolve_reranker_path(new), root / 'reranker')
            with warnings.catch_warnings(record=True) as issued:
                warnings.simplefilter('always')
                self.assertEqual(resolve_reranker_path(old, root / 'reranker'), root / 'reranker')
                self.assertTrue(issued)
            with self.assertRaises(ValueError): resolve_reranker_path(new, root / 'other')
            with self.assertRaises(ValueError): resolve_reranker_path(old)


class ModelListTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_list_is_default_first_and_hides_secrets(self):
        data = settings_data()
        second = dict(data['models'][0], id='second', label='Second')
        second['capabilities'] = dict(second['capabilities'], tools=False)
        data['models'].append(second)
        data['default_model'] = 'second'
        with patch('routers.ai_v1.load_model_settings', return_value=settings(data)):
            response = await models_list(user=object())
        self.assertEqual([m['id'] for m in response['models']], ['second', 'test'])
        self.assertFalse(response['models'][0]['agent_supported'])
        self.assertNotIn('base_url', str(response))
        self.assertNotIn('api_key_env', str(response))
