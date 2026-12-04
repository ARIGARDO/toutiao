import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from services.rag.search import _verify_reranker, open_search


class FactoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_artifact_verification_and_path_safety(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'model.safetensors').write_bytes(b'test')
            manifest=root/'manifest.json'
            entry={'model':'BAAI/bge-reranker-base','sha256':{'model.safetensors':hashlib.sha256(b'test').hexdigest()}}
            manifest.write_text(json.dumps([entry]))
            await _verify_reranker(root,manifest)
            (root/'model.safetensors').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                await _verify_reranker(root,manifest)
            entry['sha256']={'../outside':'0'*64}
            manifest.write_text(json.dumps([entry]))
            with self.assertRaises(ValueError):
                await _verify_reranker(root,manifest)

    async def test_lifetime_closes_owned_resources_on_error(self):
        config=SimpleNamespace(identity=lambda:'identity', model_manifest='unused', qdrant_url='x',
            version='v1',alias='news',embedding_path='embedding',device='cpu',legacy_manifest=None)
        store=Mock(collection='news_v1')
        embedding=Mock()
        reranker=Mock()
        with patch('services.rag.search._verify_reranker', new_callable=AsyncMock), \
             patch('services.rag.vector_store.VectorStore',return_value=store), \
             patch('services.rag.local_models.LocalModel',side_effect=[embedding,reranker]):
            with self.assertRaisesRegex(RuntimeError,'test'):
                async with open_search(config, Mock(), 'reranker') as service:
                    self.assertIsNotNone(service)
                    raise RuntimeError('test')
        store.close.assert_called_once()
        embedding.close.assert_called_once()
        reranker.close.assert_called_once()

    async def test_close_failure_still_releases_remaining_resources(self):
        config=SimpleNamespace(identity=lambda:'identity',model_manifest='unused',qdrant_url='x',
            version='v1',alias='news',embedding_path='embedding',device='cpu',legacy_manifest=None)
        store, embedding, reranker = Mock(collection='news_v1'), Mock(), Mock()
        embedding.close.side_effect=RuntimeError('close failed')
        with patch('services.rag.search._verify_reranker', new_callable=AsyncMock), \
             patch('services.rag.vector_store.VectorStore',return_value=store), \
             patch('services.rag.local_models.LocalModel',side_effect=[embedding,reranker]):
            with self.assertRaisesRegex(RuntimeError, 'close failed'):
                async with open_search(config, Mock(), 'reranker'):
                    pass
        reranker.close.assert_called_once()
        store.close.assert_called_once()
