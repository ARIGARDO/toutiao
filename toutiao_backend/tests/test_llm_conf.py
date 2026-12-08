import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from config.llm_conf import ModelConfigError, ModelSettings, get_api_key, load_model_settings


def settings_data():
    return {'default_model': 'test', 'models': [{
        'id': 'test', 'label': '测试', 'protocol': 'openai', 'model': 'test-upstream',
        'base_url': 'https://example.test/v1', 'api_key_env': 'TEST_KEY',
        'max_output_tokens': 64,
        'capabilities': {'streaming': True, 'structured_output': True, 'tools': True,
                         'structured_method': 'json_schema', 'context_window': 1000,
                         'source': 'Synthetic test contract'}}]}


def settings(data=None):
    return ModelSettings.model_validate_json(json.dumps(settings_data() if data is None else data))


class ConfigTests(unittest.TestCase):
    def test_selection_and_public_projection(self):
        conf = settings()
        self.assertEqual(conf.select().id, 'test')
        self.assertEqual(conf.select('test').model, 'test-upstream')
        public = json.dumps(conf.public_models())
        for private in ['base_url', 'api_key_env', 'TEST_KEY', 'example.test', 'test-upstream']:
            self.assertNotIn(private, public)
        for invalid in ['', ' ', 'missing', None, 1, True, [], {}]:
            if invalid is None:
                continue  # Explicit None means server default.
            with self.subTest(value=invalid), self.assertRaises(ModelConfigError):
                conf.select(invalid)

    def test_invalid_contracts(self):
        variants = [('id', ''), ('protocol', 'other'), ('api_key_env', 'secret-key'),
                    ('max_output_tokens', 0), ('max_output_tokens', -1),
                    ('max_output_tokens', True), ('max_output_tokens', 1000),
                    ('max_output_tokens', 1001), ('max_output_tokens', '64'),
                    ('model', ' '), ('base_url', 'https://user:secret@example.test'),
                    ('base_url', 'http://example.test'), ('base_url', 'https://x.test/?key=secret'),
                    ('base_url', 'https://x.test:bad'), ('api_key', 'never-allowed')]
        for key, value in variants:
            data = settings_data(); data['models'][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                settings(data)
        for field, value in [('default_model', 'missing'), ('models', []), ('models', None)]:
            data = settings_data(); data[field] = value
            with self.assertRaises(ValueError): settings(data)
        data = settings_data(); data['models'] *= 2
        with self.assertRaises(ValueError): settings(data)
        data = settings_data(); data['models'][0]['capabilities']['structured_method'] = None
        with self.assertRaises(ValueError): settings(data)

    def test_policy_boundaries(self):
        for field, values in {'retries': [-1, 3, True], 'total_timeout': [0, -1, float('inf'), float('nan')],
                              'first_content_timeout': [0], 'retry_delay': [-1]}.items():
            for value in values:
                data = settings_data(); data['policy'] = {field: value}
                with self.subTest(field=field, value=value), self.assertRaises(ValueError): settings(data)
        data = settings_data(); data['models'][0]['max_output_tokens'] = 999
        self.assertEqual(settings(data).select().max_output_tokens, 999)

    def test_missing_secret_and_safe_config_errors(self):
        model = settings().select()
        for env in [{}, {'TEST_KEY': ''}, {'TEST_KEY': ' '}, {'TEST_KEY': 'bad\nvalue'}]:
            with self.assertRaises(ModelConfigError): get_api_key(model, env)
        self.assertEqual(get_api_key(model, {'TEST_KEY': 'test-secret'}), 'test-secret')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'config.json'
            path.write_text('{"api_key":"sensitive-placeholder"}')
            with self.assertRaises(ModelConfigError) as caught: load_model_settings(path)
            self.assertNotIn('sensitive-placeholder', str(caught.exception))
            path.unlink()
            with self.assertRaises(ModelConfigError): load_model_settings(path)

class MigrationConfigTests(unittest.TestCase):
    def test_local_and_docker_endpoints_are_narrowly_allowed(self):
        data = settings_data()
        for endpoint in ['http://127.0.0.1:11434/v1', 'http://host.docker.internal:11434/v1']:
            data['models'][0]['base_url'] = endpoint
            self.assertEqual(settings(data).select().base_url, endpoint)
        for endpoint in ['http://192.168.1.1:11434/v1', 'http://host.docker.internal.evil:11434/v1']:
            data['models'][0]['base_url'] = endpoint
            with self.assertRaises(ValueError): settings(data)

    def test_multiple_models_and_credential_name(self):
        data = settings_data()
        second = copy.deepcopy(data['models'][0])
        second.update(id='another', protocol='anthropic', api_key_env='ANTHROPIC_API_KEY')
        data['models'].append(second)
        conf = settings(data)
        self.assertEqual(conf.select().id, 'test')
        self.assertEqual(conf.select('another').protocol, 'anthropic')
        with self.assertRaisesRegex(ModelConfigError, 'ANTHROPIC_API_KEY'):
            get_api_key(conf.select('another'), {})
