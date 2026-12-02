"""Offline entry-point checks: no credential and no external network required."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class EntryTests(unittest.TestCase):
    def run_cli(self, *args):
        result = subprocess.run([sys.executable, str(ROOT/'scripts/llm_smoke.py'),
            '--config',str(ROOT/'config/llm_models.example.json'),*args],capture_output=True,text=True)
        return result.returncode,json.loads(result.stdout)

    def test_public_allowlist_without_secret(self):
        code, result = self.run_cli('--list')
        self.assertEqual(code,0); self.assertEqual(result['models'][0]['id'],'example-model')
        for value in ['base_url','api_key_env','MODEL_API_KEY','provider.example']:
            self.assertNotIn(value,json.dumps(result))

    def test_default_does_not_call_a_real_provider(self):
        code, result = self.run_cli()
        self.assertEqual(code,1); self.assertEqual(result['code'],'configuration')

    def test_invalid_model_rejected_before_credentials(self):
        code, result = self.run_cli('--live','--model','not-allowed','--mode','generate')
        self.assertEqual(code,1); self.assertEqual(result['code'],'invalid_model')
