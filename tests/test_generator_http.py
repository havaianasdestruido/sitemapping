import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


def load_generator_with_fake_requests():
    fake_requests = types.ModuleType("requests")

    class RequestException(Exception):
        pass

    fake_requests.RequestException = RequestException
    fake_requests.get = fake_requests.post = Mock(side_effect=AssertionError("unexpected API call"))
    spec = importlib.util.spec_from_file_location("generate_report_http_test", ROOT / "scripts/generate_report.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, {"GITHUB_TOKEN": "test-token", "GITHUB_ACTOR": "test-user"}), patch.dict(
        sys.modules, {"requests": fake_requests}
    ):
        spec.loader.exec_module(module)
    return module


class FakeResponse:
    def __init__(self, status_code, payload=None, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class GeneratorHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.generator = load_generator_with_fake_requests()

    def setUp(self):
        self.generator.API_ERRORS.clear()

    def test_request_refuses_untrusted_origins_before_sending_credentials(self):
        get = Mock()
        with patch.object(self.generator.requests, "get", get):
            result = self.generator.safe_request("https://attacker.example/collect")
        self.assertEqual(result, [])
        get.assert_not_called()
        self.assertEqual(self.generator.API_ERRORS[-1]["status"], "blocked_untrusted_url")
        self.assertNotIn("attacker.example", self.generator.API_ERRORS[-1]["url"])

    def test_get_uses_a_bounded_timeout_and_auth_header(self):
        get = Mock(return_value=FakeResponse(200, {"ok": True}))
        with patch.object(self.generator.requests, "get", get):
            result = self.generator.safe_request("https://api.github.com/test")
        self.assertEqual(result, {"ok": True})
        self.assertEqual(get.call_args.kwargs["timeout"], (5, 30))
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "token test-token")

    def test_transient_network_error_is_retried(self):
        get = Mock(side_effect=[self.generator.requests.RequestException("temporary"), FakeResponse(200, [])])
        with patch.object(self.generator.requests, "get", get), patch.object(self.generator.time, "sleep"):
            result = self.generator.safe_request("https://api.github.com/test")
        self.assertEqual(result, [])
        self.assertEqual(get.call_count, 2)
        self.assertEqual(self.generator.API_ERRORS, [])

    def test_transient_server_error_is_retried(self):
        get = Mock(side_effect=[FakeResponse(503, text="unavailable"), FakeResponse(200, [1])])
        with patch.object(self.generator.requests, "get", get), patch.object(self.generator.time, "sleep"):
            result = self.generator.safe_request("https://api.github.com/test")
        self.assertEqual(result, [1])
        self.assertEqual(get.call_count, 2)

    def test_rate_limit_responses_stop_without_retrying(self):
        for response in (
            FakeResponse(403, text="secondary rate limit"),
            FakeResponse(403, headers={"X-RateLimit-Remaining": "0"}),
            FakeResponse(403, headers={"Retry-After": "90"}),
            FakeResponse(429),
        ):
            with self.subTest(status=response.status_code, headers=response.headers):
                with patch.object(self.generator.requests, "get", return_value=response) as get, patch.object(
                    self.generator.time, "sleep"
                ) as sleep:
                    with self.assertRaisesRegex(RuntimeError, "rate limit reached"):
                        self.generator.safe_request("https://api.github.com/test")
                    get.assert_called_once()
                    sleep.assert_not_called()

    def test_ordinary_forbidden_response_still_records_a_category_warning(self):
        with patch.object(self.generator.requests, "get", return_value=FakeResponse(403, text="Forbidden")):
            self.assertEqual(self.generator.safe_request("https://api.github.com/test"), [])
        self.assertEqual(self.generator.API_ERRORS[-1]["status"], 403)

    def test_partial_graphql_errors_are_not_published_as_empty_sections(self):
        response = FakeResponse(200, {
            "data": {"repository": {"refs": None}},
            "errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}],
        })
        with patch.object(self.generator.requests, "post", return_value=response) as post:
            with self.assertRaisesRegex(RuntimeError, "rate limit exceeded"):
                self.generator.repository_query("RepositoryActivity", "test-user", "repo")
        post.assert_called_once()

    def test_invalid_json_is_reported_and_returns_empty_data(self):
        get = Mock(return_value=FakeResponse(200, ValueError("bad JSON")))
        with patch.object(self.generator.requests, "get", get):
            result = self.generator.safe_request("https://api.github.com/test")
        self.assertEqual(result, [])
        self.assertEqual(self.generator.API_ERRORS[-1]["status"], "invalid_json")

    def test_untrusted_markdown_cannot_add_autolinks_or_emphasis(self):
        escaped = self.generator.esc("https://outside.example **bold**")
        self.assertIn(r"https\:\/\/outside\.example", escaped)
        self.assertNotIn("**", escaped)

    def test_code_spans_are_valid_for_empty_and_backtick_values(self):
        self.assertEqual(self.generator.code_span(""), "—")
        self.assertEqual(self.generator.code_span("has `tick"), "``has `tick``")

    def test_markdown_links_and_images_use_strict_host_allowlists(self):
        self.assertIsNotNone(self.generator.safe_markdown_url("https://github.com/owner/repo"))
        self.assertIsNone(self.generator.safe_markdown_url("https://github.com.evil.test/owner/repo"))
        self.assertIsNone(self.generator.safe_markdown_url("https://user:pass@github.com/owner/repo"))
        self.assertEqual(self.generator.md_link("label", "javascript:alert(1)"), "label")
        self.assertNotIn("](<", self.generator.md_link("label", "https://outside.example/"))
        self.assertEqual(self.generator.md_image("avatar", "https://github.com/owner/repo"), "")

    def test_profile_failure_stops_before_generating_a_new_report(self):
        with patch.object(self.generator, "safe_request", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "existing report and exports were left untouched"):
                self.generator.build_report()

    def test_atomic_write_keeps_previous_file_when_writer_fails(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text("previous", encoding="utf-8")

            def fail_after_partial_write(handle):
                handle.write("partial")
                raise RuntimeError("simulated interruption")

            with self.assertRaisesRegex(RuntimeError, "simulated interruption"):
                self.generator.atomic_write(str(path), fail_after_partial_write)
            self.assertEqual(path.read_text(encoding="utf-8"), "previous")
            self.assertEqual(list(Path(directory).glob(".*.tmp")), [])


class GeneratorBatchTests(unittest.TestCase):
    def setUp(self):
        self.generator = load_generator_with_fake_requests()

    @staticmethod
    def commit(index):
        return {
            "oid": f"{index:040x}", "message": f"commit {index}\n\nbody",
            "author": {"name": "Tester"}, "authoredDate": "2026-01-01T00:00:00Z",
        }

    def test_two_branches_and_twenty_prs_need_only_two_per_repo_calls(self):
        user = "test-user"
        base = f"https://github.com/{user}/demo"
        rest = {
            f"/users/{user}": {"login": user, "public_repos": 1},
            f"/users/{user}/repos": [{
                "name": "demo", "owner": {"login": user}, "html_url": base,
                "forks_count": 0, "stargazers_count": 0, "open_issues_count": 10,
            }],
            f"/repos/{user}/demo/contributors": [{"login": user, "contributions": 5}],
            f"/users/{user}/followers": [], f"/users/{user}/following": [], f"/users/{user}/starred": [],
        }
        commits = [self.commit(i) for i in range(5)]
        prs = [{
            "number": i, "title": f"change {i}", "url": f"{base}/pull/{i}", "author": {"login": user},
            "createdAt": "2026-01-01T00:00:00Z", "mergedAt": "2026-01-02T00:00:00Z" if i > 10 else None,
            "baseRefName": "main", "headRefName": "topic", "commits": {
                "totalCount": 35, "nodes": [{"commit": c} for c in commits],
            },
        } for i in range(1, 21)]
        activity = {
            "parent": None, "openIssues": {"totalCount": 0}, "closedIssues": {"totalCount": 0},
            "releases": {"totalCount": 0}, "openPRs": {"nodes": prs[:10]}, "closedPRs": {"nodes": prs[10:]},
            "watchers": {"nodes": [{"login": user, "url": f"https://github.com/{user}"}],
                         "pageInfo": {"hasNextPage": False}},
            "languages": {"edges": [{"size": 32, "node": {"name": "Python"}}], "pageInfo": {"hasNextPage": False}},
            "refs": {"totalCount": 2, "nodes": [{"name": name, "target": {
                "oid": commits[0]["oid"], "history": {"nodes": commits, "pageInfo": {"hasNextPage": False}},
            }} for name in ("main", "topic")]},
        }

        def get(url, **kwargs):
            return FakeResponse(200, rest[url.removeprefix(self.generator.BASE_URL)])

        with patch.object(self.generator.requests, "get", side_effect=get) as rest_get, patch.object(
            self.generator.requests, "post", return_value=FakeResponse(200, {"data": {"repository": activity}})
        ) as post:
            report = self.generator.build_report()

        post.assert_called_once()
        self.assertEqual(post.call_args.args, ("https://api.github.com/graphql",))
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["operationName"], "RepositoryActivity")
        self.assertEqual(payload["variables"], {"owner": user, "repo": "demo", "branches": 8, "history": 100, "prs": 20})
        self.assertEqual(post.call_args.kwargs["timeout"], (5, 30))
        self.assertEqual(self.generator.REQUEST_COUNTS, {"REST": len(rest), "GraphQL": 1})
        self.assertEqual([call.args[0] for call in rest_get.call_args_list if "/repos/" in call.args[0]],
                         [f"https://api.github.com/repos/{user}/demo/contributors"])
        data = self.generator.DATA
        self.assertEqual(len(data["branches"]), 2)
        self.assertEqual(len(data["commits"]), 10)
        self.assertEqual(data["commits"][0]["message"], "commit 0")
        self.assertEqual(len(data["pull_requests"]), 20)
        self.assertEqual(data["pull_requests"][-1]["status"], "merged")
        self.assertEqual(data["pull_requests"][0]["commit_count"], 35)
        self.assertEqual(len(data["pull_request_commits"]), 20 * 5)
        self.assertEqual(data["pull_request_commits"][0]["message"], "commit 0")
        self.assertEqual(data["watchers"][0]["login"], user)  # Independent of stargazers.
        self.assertEqual(data["languages"][0]["percent"], 100)
        self.assertIn("Forks (0)", report)
        self.assertIn("Stargazers (0)", report)
        self.assertIn("Releases (0)", report)

    def test_long_history_uses_head_and_cursor_and_preserves_web_page_sample(self):
        commits = [self.commit(i) for i in range(115)]
        target = {"oid": commits[0]["oid"], "history": {
            "nodes": commits[:100], "pageInfo": {"hasNextPage": True, "endCursor": "cursor1"},
        }}
        more = {"object": {"history": {"nodes": commits[100:], "pageInfo": {"hasNextPage": True}}}}
        with patch.object(self.generator, "repository_query", return_value=more) as query:
            lines = self.generator.build_commits_section("owner", "demo", "feature/test", target)
        query.assert_called_once_with("BranchHistory", "owner", "demo", head=target["oid"], after="cursor1", first=15)
        self.assertEqual([c["sha"] for c in self.generator.DATA["commits"]],
                         [commits[i]["oid"] for start in (0, 35, 70, 105) for i in range(start, start + 10)])
        for previous in (34, 69, 104):
            self.assertIn(f"/commits/feature/test/?after={commits[previous]['oid']}+34", "\n".join(lines))

    def test_closed_issues_are_fetched_even_when_there_are_no_open_issues(self):
        issue = {"number": 42, "html_url": "https://github.com/u/r/issues/42", "user": {"login": "u"},
                 "title": "Fixed", "created_at": "2026-01-01"}
        activity = {"openIssues": {"totalCount": 0}, "closedIssues": {"totalCount": 1}}
        with patch.object(self.generator, "safe_request", return_value=[issue]) as request:
            self.generator.build_issues_section("u", "r", activity)
        request.assert_called_once_with("https://api.github.com/repos/u/r/issues",
                                        params={"state": "closed", "per_page": 20, "page": 1})
        self.assertEqual(self.generator.DATA["issues"][0]["number"], 42)

    def test_watcher_continuation_does_not_refetch_first_page(self):
        first = {"nodes": [{"login": "first", "url": "https://github.com/first"}],
                 "pageInfo": {"hasNextPage": True, "endCursor": "next"}}
        more = {"watchers": {"nodes": [{"login": "last", "url": "https://github.com/last"}]}}
        with patch.object(self.generator, "repository_query", return_value=more) as query:
            self.generator.build_watchers_section("u", "r", first)
        query.assert_called_once_with("MoreWatchers", "u", "r", after="next")
        self.assertEqual([w["login"] for w in self.generator.DATA["watchers"]], ["first", "last"])

    def test_truncated_language_connection_uses_the_full_breakdown(self):
        with patch.object(self.generator, "safe_request", return_value={"Python": 75, "HTML": 25}) as request:
            self.generator.build_languages_section("u", "r", {"pageInfo": {"hasNextPage": True}})
        request.assert_called_once_with("https://api.github.com/repos/u/r/languages")
        self.assertEqual([r["percent"] for r in self.generator.DATA["languages"]], [75, 25])


if __name__ == "__main__":
    unittest.main()
