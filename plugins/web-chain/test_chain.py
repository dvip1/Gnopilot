"""Run with hermes --run-module unittest discover -s plugins/web-chain."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import importlib.util

import httpx

spec = importlib.util.spec_from_file_location("chain", Path(__file__).with_name("__init__.py"))
chain = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chain)


class SearchTests(TestCase):
    def test_rate_limit(self):
        with TemporaryDirectory() as tmp, patch.object(chain, "get_hermes_home", return_value=Path(tmp)), \
                patch.object(chain, "provider_env", side_effect=lambda key: key), \
                patch.object(httpx, "post") as post:
            request = httpx.Request("POST", "https://example.com")
            post.side_effect = [
                httpx.Response(429, request=request),
                httpx.Response(200, request=request, json={"results": [
                    {"url": "https://example.com", "highlights": ["example"]}]}),
            ]
            result = chain.Chain().search("sample")
            self.assertEqual(result["data"]["web"][0]["description"], "example")
            first, second = post.call_args_list
            self.assertEqual(first.kwargs["headers"], {"Authorization": "Bearer TAVILY_API_KEY"})
            self.assertEqual(second.kwargs["headers"], {"x-api-key": "EXA_API_KEY"})
            self.assertEqual(second.kwargs["json"]["type"], "lite")
            self.assertFalse(chain.reserve("TAVILY", 1))
            self.assertFalse(chain.reserve("EXA", 1))
