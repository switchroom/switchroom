"""Opt-in recipes: gated A2A, reviewed artifact publishing, coding plans,
OpenRouter and Perplexity search.

Gated A2A and artifact publishing are Compose fragments layered over the
starter overlay. These tests hold the isolation rules from docs/sidecars.md
for every fragment, keep each recipe off unless its fragment is layered, and
exercise the artifact origin's review gate directly.

Coding plans, OpenRouter and Perplexity search are config recipes: one name
under `recipes:` in the overlay's defaults.yaml layers their
recipes/<id>/fleet-config.yaml. ConfigRecipeTests renders the starter with
each one, alone and together, and holds their billing rules.
"""
from __future__ import annotations

import hashlib
import http.client
import http.server
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECIPES = ROOT / "recipes"
OVERLAY = ROOT / "examples" / "overlay-repo"
CONTRACT = ROOT / "contracts" / "plugins.json"
EVIDENCE = ROOT / "docs" / "opt-in-recipes-acceptance.md"
ARTIFACT = RECIPES / "artifact-publishing"
DIGEST_REF = re.compile(r"^[a-z0-9.-]+(?:/[a-z0-9._-]+)+@sha256:[0-9a-f]{64}$")
AGENTS = {"ops", "worker"}
FRAGMENTS = {
    "agent-to-agent": RECIPES / "a2a" / "compose.a2a.yaml",
    "artifact-publishing": ARTIFACT / "compose.artifact-publishing.yaml",
}
CONFIG_RECIPES = {name: RECIPES / name / "fleet-config.yaml"
                  for name in ("coding-plans", "openrouter", "perplexity-search", "trusted-unattended-work")}
STARTER = OVERLAY / "fleet-config"
# Which starter agents each recipe may touch. Everyone else stays unchanged.
OPTED_IN = {"agent-to-agent": {"ops", "worker"}, "artifact-publishing": {"ops"}}
UUID_A = "1b4e28ba-2fa1-4d2b-883f-0016d3cca427"
UUID_B = "6fa459ea-ee8a-4ca4-894e-db77e160355e"

try:
    import yaml
    HAVE_YAML = True
except ImportError:  # pragma: no cover - the CI source-tests venv has PyYAML
    HAVE_YAML = False


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _networks(service: dict) -> set[str]:
    nets = service.get("networks") or []
    return set(nets) if isinstance(nets, list) else set(nets)


class RecipeContractTests(unittest.TestCase):
    def test_every_opt_in_entry_names_a_recipe_with_docs_and_a_fragment(self) -> None:
        opt_in = json.loads(CONTRACT.read_text(encoding="utf-8"))["public_base"]["opt_in"]
        self.assertEqual({o["id"] for o in opt_in}, set(FRAGMENTS) | set(CONFIG_RECIPES))
        for entry in opt_in:
            with self.subTest(recipe=entry["id"]):
                recipe = ROOT / entry["recipe"]
                fragment = FRAGMENTS.get(entry["id"]) or CONFIG_RECIPES[entry["id"]]
                self.assertTrue((recipe / "README.md").is_file())
                self.assertEqual(fragment.parent, recipe.resolve())
                self.assertTrue(fragment.is_file())

    def test_recipes_are_not_defaults(self) -> None:
        base = json.loads(CONTRACT.read_text(encoding="utf-8"))["public_base"]
        defaults = {d["id"] for d in base["default_set"]}
        self.assertFalse(defaults & (set(FRAGMENTS) | set(CONFIG_RECIPES)))
        for entry in base["opt_in"]:
            self.assertNotIn("status", entry)

    def test_starter_overlay_mentions_no_recipe(self) -> None:
        # Off unless layered: the starter compose files never reference a
        # recipe's services, networks or variables.
        for name in ("compose.yaml", "compose.sidecars.yaml"):
            text = (OVERLAY / name).read_text(encoding="utf-8")
            for needle in ("A2A_", r"\ba2a\b", "artifact-origin", "artifacts/", "recipes/"):
                with self.subTest(file=name, needle=needle):
                    self.assertIsNone(re.search(needle, text))

    def test_evidence_records_each_recipe_and_its_limits(self) -> None:
        evidence = EVIDENCE.read_text(encoding="utf-8")
        for heading in ("## A2A", "## Artifact publishing", "## Not proven here"):
            self.assertIn(heading, evidence)
        for recipe in FRAGMENTS.values():
            self.assertIn("opt-in-recipes-acceptance.md", (recipe.parent / "README.md").read_text(encoding="utf-8"))


@unittest.skipUnless(HAVE_YAML, "PyYAML is not installed")
class RecipeIsolationTests(unittest.TestCase):
    def test_every_image_is_pinned_by_digest(self) -> None:
        for recipe, path in FRAGMENTS.items():
            for name, service in _load(path)["services"].items():
                if name in AGENTS:
                    self.assertNotIn("image", service, f"{recipe} must not replace the agent image")
                    continue
                with self.subTest(recipe=recipe, service=name):
                    self.assertRegex(service["image"], DIGEST_REF)

    def test_no_host_network_privilege_socket_or_open_ports(self) -> None:
        for recipe, path in FRAGMENTS.items():
            for name, service in _load(path)["services"].items():
                with self.subTest(recipe=recipe, service=name):
                    self.assertNotIn("network_mode", service)
                    self.assertNotIn(service.get("pid"), ("host",))
                    self.assertNotIn(service.get("ipc"), ("host",))
                    self.assertFalse(service.get("privileged", False))
                    self.assertNotIn("cap_add", service)
                    for volume in service.get("volumes", []):
                        self.assertNotIn("docker.sock", str(volume))
                    for port in service.get("ports", []):
                        self.assertTrue(str(port).startswith("127.0.0.1:"), port)
                    if name in AGENTS:
                        self.assertNotIn("ports", service)

    def test_each_recipe_touches_only_the_agents_that_opt_in(self) -> None:
        for recipe, path in FRAGMENTS.items():
            touched = set(_load(path)["services"]) & AGENTS
            with self.subTest(recipe=recipe):
                self.assertEqual(touched, OPTED_IN[recipe])

    def test_internal_networks_are_joined_only_by_their_consumers(self) -> None:
        expected = {
            "agent-to-agent": {"a2a": {"ops", "worker"}},
        }
        for recipe, networks in expected.items():
            data = _load(FRAGMENTS[recipe])
            for net, members in networks.items():
                with self.subTest(recipe=recipe, network=net):
                    self.assertIs(data["networks"][net].get("internal"), True)
                    joined = {n for n, s in data["services"].items() if net in _networks(s)}
                    self.assertEqual(joined, members)

    def test_a_published_port_sits_alone_on_its_ingress_network(self) -> None:
        for recipe, path in FRAGMENTS.items():
            data = _load(path)
            for name, service in data["services"].items():
                if not service.get("ports"):
                    continue
                with self.subTest(recipe=recipe, service=name):
                    for net in _networks(service):
                        joined = {n for n, s in data["services"].items() if net in _networks(s)}
                        if not data["networks"][net].get("internal"):
                            self.assertEqual(joined, {name}, f"{net} must hold only the publishing service")

    def test_a2a_trusts_only_named_peers(self) -> None:
        data = _load(FRAGMENTS["agent-to-agent"])
        peers = {"ops": "worker", "worker": "ops"}
        for agent, peer in peers.items():
            env = data["services"][agent]["environment"]
            with self.subTest(agent=agent):
                self.assertEqual(env["A2A_TRUSTED_PEERS"], peer)
                self.assertEqual(env["A2A_ALLOW_ALL_USERS"], "false")
                self.assertEqual(env["A2A_AGENT_NAME"], agent)
                self.assertEqual(env["A2A_PORT"], "9900")
                for secret in ("A2A_PEER_TOKENS", "A2A_BEARER_TOKEN"):
                    self.assertNotIn(secret, env, "tokens belong in the agent's env file")
                self.assertNotIn("ports", data["services"][agent])
        self.assertEqual(set(data["services"]), set(peers))

    def test_artifact_origin_is_read_only_and_out_of_agent_reach(self) -> None:
        data = _load(FRAGMENTS["artifact-publishing"])
        origin = data["services"]["artifact-origin"]
        self.assertEqual(origin["user"], "65534:65534")
        self.assertIs(origin["read_only"], True)
        self.assertEqual(origin["cap_drop"], ["ALL"])
        self.assertIn("no-new-privileges:true", origin["security_opt"])
        self.assertEqual(origin["ports"], ["127.0.0.1:${ARTIFACT_ORIGIN_PORT:-8647}:8647"])
        for volume in origin["volumes"]:
            self.assertTrue(volume.endswith(":ro"), volume)
        # The manifest directory, never the file: a file bind mount would pin
        # the inode that review_artifact.py replaces.
        self.assertIn("./artifacts/review:/review:ro", origin["volumes"])
        ops = data["services"]["ops"]
        self.assertEqual(ops["volumes"], ["./artifacts/outbox/ops:/opt/data/workspace/outbox"])
        self.assertNotIn("networks", ops)
        for volume in ops["volumes"]:
            self.assertNotIn("review", volume)

    def _require_compose(self) -> None:
        # CI must run the composed checks; only a local run without Docker may skip.
        available = shutil.which("docker") is not None and subprocess.run(
            ["docker", "compose", "version"], capture_output=True, text=True, check=False).returncode == 0
        if not available:
            if os.environ.get("CI"):
                self.fail("docker compose is required in CI for the composed recipe checks")
            self.skipTest("docker compose is not available")

    def _compose(self, overlay: Path, fragments: list[Path], tail: list[str]) -> subprocess.CompletedProcess:
        env = dict(os.environ, HERMES_FLEET_IMAGE="ghcr.io/example/hermes-fleet@sha256:" + "0" * 64)
        args = ["docker", "compose", "-f", "compose.yaml", "-f", "compose.sidecars.yaml"]
        for path in fragments:
            args += ["-f", str(path)]
        return subprocess.run(args + tail, cwd=overlay, env=env, capture_output=True, text=True, check=False,
                              timeout=120)

    def _overlay(self, tmp: str) -> Path:
        overlay = Path(tmp) / "overlay"
        shutil.copytree(OVERLAY, overlay)
        (overlay / "secrets").mkdir(exist_ok=True)
        return overlay

    def test_docker_compose_config_accepts_each_layered_combination(self) -> None:
        self._require_compose()
        with tempfile.TemporaryDirectory() as tmp:
            overlay = self._overlay(tmp)
            combos = [[p] for p in FRAGMENTS.values()] + [list(FRAGMENTS.values())]
            for combo in combos:
                with self.subTest(combo=[p.name for p in combo]):
                    result = self._compose(overlay, combo, ["config", "-q"])
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_a2a_listener_reach_matches_the_documented_boundary(self) -> None:
        """The A2A listener answers on every network its agent is on, never on the host.

        recipes/a2a/README.md and the compose.a2a.yaml header name exactly which
        starter sidecars share a network with each agent, and so can open a
        connection to 9900 and be refused only by the token and
        A2A_TRUSTED_PEERS. Compose the documented layering (with the optional
        1Password profile on, so every sidecar is present) and hold the docs to it.
        """
        self._require_compose()
        shared = {"ops": {"worker", "honcho", "voice", "onepassword-connect-api"},
                  "worker": {"ops", "honcho", "onepassword-connect-api"}}
        combos = {
            "a2a": ([FRAGMENTS["agent-to-agent"]], shared),
            "all recipes": (list(FRAGMENTS.values()),
                            shared),
        }
        docs = {
            "README": (RECIPES / "a2a" / "README.md").read_text(encoding="utf-8"),
            "compose header": FRAGMENTS["agent-to-agent"].read_text(encoding="utf-8").split("\nx-a2a-listener")[0],
        }
        with tempfile.TemporaryDirectory() as tmp:
            overlay = self._overlay(tmp)
            for label, (fragments, expected) in combos.items():
                with self.subTest(combo=label):
                    result = self._compose(overlay, fragments, ["--profile", "onepassword", "config", "--format", "json"])
                    self.assertEqual(result.returncode, 0, result.stderr)
                    services = json.loads(result.stdout)["services"]
                    for agent, neighbours in expected.items():
                        service = services[agent]
                        self.assertEqual(service["environment"]["A2A_HOST"], "0.0.0.0")
                        self.assertEqual(service["environment"]["A2A_PORT"], "9900")
                        self.assertNotIn("ports", service, f"{agent} must publish nothing on the host")
                        nets = set(service.get("networks") or {})
                        self.assertIn("a2a", nets)
                        reach = {name for name, other in services.items()
                                 if name != agent and nets & set(other.get("networks") or {})}
                        self.assertEqual(reach, neighbours, f"who can reach {agent}:9900 changed; update the docs")
                    for name, service in services.items():
                        for port in service.get("ports") or []:
                            self.assertNotIn(str(port.get("target")), {"9900"}, name)
                            self.assertNotIn(str(port.get("published")), {"9900"}, name)
        named = set().union(*shared.values()) - set(AGENTS)
        for doc, text in docs.items():
            with self.subTest(doc=doc):
                for claim in ("Reachable only by peers", "nobody else can"):
                    self.assertNotIn(claim, text)
                for sidecar in named:
                    self.assertIn(sidecar, text, f"{doc} must name {sidecar} as able to reach 9900")
                for network in ("honcho", "onepassword", "voice"):
                    self.assertIn(network, text)
                self.assertIn("A2A_TRUSTED_PEERS", text)
                self.assertRegex(text, r"never\s+(?:#\s+)?published on the host")


class ArtifactOriginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.proxy = _module("origin_proxy", ARTIFACT / "origin_proxy.py")
        cls.review = _module("review_artifact", ARTIFACT / "review_artifact.py")
        cls.verify = _module("verify_artifact", ARTIFACT / "verify_artifact.py")

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.outbox = root / "outbox"
        self.outbox.mkdir()
        self.manifest = root / "review" / "reviewed.json"
        (self.outbox / "report.html").write_bytes(b"<h1>reviewed</h1>\n")
        (self.outbox / "draft.html").write_bytes(b"<h1>draft</h1>\n")

    def _approve(self, name: str = "report.html") -> str:
        return self.review.approve(self.outbox, self.manifest, name)

    def _get(self, path: str, method: str = "GET", headers: dict | None = None):
        return self.proxy.resolve(method, path, {k.lower(): v for k, v in (headers or {}).items()},
                                  str(self.outbox), str(self.manifest), self.proxy.DEFAULT_MAX_BYTES)

    def _refused(self, path: str, status: int, method: str = "GET", headers: dict | None = None) -> None:
        with self.assertRaises(self.proxy.Refused) as caught:
            self._get(path, method, headers)
        self.assertEqual(caught.exception.status, status, caught.exception.reason)

    def test_serves_exactly_the_reviewed_bytes(self) -> None:
        key = self._approve()
        status, headers, body = self._get(f"/artifact/{key}/")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"<h1>reviewed</h1>\n")
        self.assertEqual(headers["X-Artifact-SHA256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        self.assertIn("sandbox", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        status, _, head_body = self._get(f"/artifact/{key}/", method="HEAD")
        self.assertEqual((status, head_body), (200, b""))

    def test_refuses_an_unreviewed_artifact(self) -> None:
        self._approve()
        self._refused(f"/artifact/{UUID_B}/", 404)
        self._refused("/artifact/draft.html/", 404)
        self._refused("/draft.html", 404)

    def test_refuses_an_artifact_changed_after_review(self) -> None:
        key = self._approve()
        (self.outbox / "report.html").write_bytes(b"<h1>swapped</h1>\n\n")
        self._refused(f"/artifact/{key}/", 409)
        (self.outbox / "report.html").write_bytes(b"<h1>SWAPPED</h1>\n")  # same size, other bytes
        self._refused(f"/artifact/{key}/", 409)

    def test_withdrawal_takes_effect_at_once(self) -> None:
        key = self._approve()
        self.assertEqual(self._get(f"/artifact/{key}/")[0], 200)
        self.assertTrue(self.review.withdraw(self.manifest, key))
        self._refused(f"/artifact/{key}/", 404)

    def test_refuses_methods_queries_credentials_bodies_and_odd_paths(self) -> None:
        key = self._approve()
        good = f"/artifact/{key}/"
        self._refused(good, 405, method="POST")
        self._refused(good, 405, method="PUT")
        self._refused(good + "?x=1", 400)
        self._refused(good, 400, headers={"Cookie": "a=b"})
        self._refused(good, 400, headers={"Authorization": "Bearer x"})
        self._refused(good, 400, headers={"Content-Length": "3"})
        self._refused(good, 400, headers={"Transfer-Encoding": "chunked"})
        self._refused(f"/artifact/{key}/%2e%2e/", 400)
        self._refused(f"/artifact/{key}/../", 404)
        self._refused(f"/artifact//{key}/", 400)
        self._refused("http://example.test" + good, 400)
        self._refused(f"/artifact/{key.upper()}/", 404)
        self._refused(f"/artifact/{key}", 404)

    def test_a_missing_or_malformed_manifest_serves_nothing(self) -> None:
        self._refused(f"/artifact/{UUID_A}/", 503)
        self.manifest.parent.mkdir(parents=True)
        for bad in ("not json", json.dumps({"schema_version": 2, "artifacts": {}}),
                    json.dumps({"schema_version": 1, "artifacts": {UUID_A: {"path": "../etc/passwd",
                                                                            "sha256": "0" * 64, "size": 1}}}),
                    json.dumps({"schema_version": 1, "artifacts": {UUID_A: {"path": "/etc/passwd",
                                                                            "sha256": "0" * 64, "size": 1}}}),
                    json.dumps({"schema_version": 1, "artifacts": {"not-a-uuid": {"path": "a", "sha256": "0" * 64,
                                                                                 "size": 1}}})):
            with self.subTest(manifest=bad[:40]):
                self.manifest.write_text(bad, encoding="utf-8")
                self._refused(f"/artifact/{UUID_A}/", 503)

    def test_refuses_a_symlink_swapped_in_after_review(self) -> None:
        key = self._approve()
        secret = Path(self.tmp.name) / "secret.txt"
        secret.write_bytes(b"<h1>reviewed</h1>\n")  # even identical bytes are not served through a link
        (self.outbox / "report.html").unlink()
        (self.outbox / "report.html").symlink_to(secret)
        self._refused(f"/artifact/{key}/", 404)

    def test_refuses_an_artifact_over_the_size_limit(self) -> None:
        key = self._approve()
        with self.assertRaises(self.proxy.Refused) as caught:
            self.proxy.resolve("GET", f"/artifact/{key}/", {}, str(self.outbox), str(self.manifest), 4)
        self.assertEqual(caught.exception.status, 413)

    def test_review_refuses_links_and_paths_outside_the_outbox(self) -> None:
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        (self.outbox / "link.txt").symlink_to(outside)
        for name in ("link.txt", "../outside.txt", "/etc/passwd", "missing.txt"):
            with self.subTest(name=name), self.assertRaises((SystemExit, ValueError)):
                self._approve(name)
        self.assertFalse(self.manifest.exists())

    def test_verify_requires_exact_200_and_matching_bytes(self) -> None:
        key = self._approve()
        handler = self.proxy.make_handler(str(self.outbox), str(self.manifest), self.proxy.DEFAULT_MAX_BYTES)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        good = hashlib.sha256(b"<h1>reviewed</h1>\n").hexdigest()
        self.assertTrue(self.verify.verify(f"{base}/artifact/{key}/", good).startswith("ok:"))
        self.assertTrue(self.verify.verify(f"{base}/artifact/{key}/", "0" * 64).startswith("failed:"))
        self.assertTrue(self.verify.verify(f"{base}/artifact/{UUID_B}/", good).startswith("failed: HTTP 404"))
        self.assertTrue(self.verify.verify(f"{base}/artifact/{key}/?x", good).startswith("refused"))
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        conn.request("POST", f"/artifact/{key}/", body=b"x")
        self.assertEqual(conn.getresponse().status, 405)
        conn.close()

    def test_verify_refuses_a_redirect(self) -> None:
        class Redirect(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(302)
                self.send_header("Location", "/login")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/artifact/{UUID_A}/"
        self.assertEqual(self.verify.verify(url, "0" * 64), "failed: HTTP 302, expected exactly 200")



# Synthetic keys and the plan endpoints the coding-plans recipe requires.
CODING_ENV = {
    "KIMI_API_KEY": "synthetic-kimi-SECRET", "KIMI_BASE_URL": "https://api.kimi.com/coding",
    "GLM_API_KEY": "synthetic-glm-SECRET", "GLM_BASE_URL": "https://api.z.ai/api/coding/paas/v4",
    "ALIBABA_CODING_PLAN_API_KEY": "synthetic-alibaba-SECRET",
}
OPENROUTER_ENV = {"OPENROUTER_API_KEY": "synthetic-openrouter-SECRET"}
PERPLEXITY_ENV = {"PERPLEXITY_API_KEY": "synthetic-pplx-SECRET"}
CLAUDE_ENV = {"CLAUDE_CONFIG_DIR": "/opt/data/.claude-login-dir"}
OPT_IN_PROVIDERS = {"kimi-coding", "zai", "alibaba-coding-plan", "openrouter"}


@unittest.skipUnless(HAVE_YAML, "PyYAML is not installed")
class ConfigRecipeTests(unittest.TestCase):
    """One line under recipes: turns an opt-in recipe on; nothing else does."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.sd = _module("switchroom_defaults", ROOT / "scripts" / "switchroom_defaults.py")
        cls.fx = _module("starter_overlay_fixture", ROOT / "tests" / "starter_overlay_fixture.py")

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def render(self, recipes=(), env: dict | None = None, agent_body: str = "values: {}\n", claude: bool = True,
               config_dir: Path | None = None):
        env = dict(CLAUDE_ENV if claude else {}, **(env or {}))
        config_dir = config_dir or (self.fx.layered(STARTER, list(recipes)) if recipes else STARTER)
        if agent_body != "values: {}\n":
            copy = self.tmp / f"agent-{len(list(self.tmp.iterdir()))}"
            shutil.copytree(config_dir, copy)
            (copy / "agents" / "ops.yaml").write_text(
                "profile: ops\nrole: operator\napply_mode: merge\n" + agent_body, encoding="utf-8")
            config_dir = copy
        root = self.fx.full_container_root(self.tmp / f"root-{len(list(self.tmp.iterdir()))}", env,
                                           claude_login=claude)
        paths = self.sd.ContainerPaths(root=root, hermes_home="/opt/data", voice_probe=self.fx.healthy_voice)
        rendered = self.sd.render(config_dir, "ops", self.sd.env_names(env), CONTRACT, environ=env, paths=paths)
        return rendered, env, paths

    def providers(self, rendered) -> set[str]:
        return set(self.sd.rendered_role_providers(rendered.config))

    def test_the_starter_layers_no_recipe(self) -> None:
        doc = self.sd.load_yaml(STARTER / "defaults.yaml")
        self.assertEqual(doc["recipes"], [])
        self.assertFalse(set(doc["granted_providers"]) & OPT_IN_PROVIDERS)
        self.assertNotIn("web-search", doc["defaults"])
        rendered, env, _ = self.render(env=dict(CODING_ENV, **OPENROUTER_ENV, **PERPLEXITY_ENV))
        # Every key set, yet nothing opt-in is used: the recipe line is the only switch.
        self.assertFalse(self.providers(rendered) & OPT_IN_PROVIDERS)
        self.assertNotIn("web-perplexity", rendered.leaves["plugins.enabled"])
        self.assertNotIn("web.search_backend", rendered.leaves)
        self.assertNotIn("_switchroom.recipes", rendered.leaves)
        self.assertEqual(set(rendered.plan_decisions), set(self.sd.PLANS))
        for leaf in ("approvals.cron_mode", "approvals.single_query_mode", "approvals.unattended_mode"):
            self.assertEqual(rendered.leaves[leaf], "deny", leaf)

    def test_each_recipe_alone_and_all_together_render(self) -> None:
        env = dict(CODING_ENV, **OPENROUTER_ENV, **PERPLEXITY_ENV)
        for recipes in (["coding-plans"], ["openrouter"], ["perplexity-search"], ["trusted-unattended-work"],
                        ["coding-plans", "openrouter", "perplexity-search", "trusted-unattended-work"]):
            with self.subTest(recipes=recipes):
                rendered, _, paths = self.render(recipes, env)
                self.assertEqual(rendered.leaves["_switchroom.recipes"], recipes)
                lines, problems = self.sd.diagnose(rendered.config, env, CONTRACT, check_files=True, paths=paths)
                self.assertEqual(problems, [])
                # Claude still leads: the starter's routing is unchanged by a recipe.
                self.assertEqual(rendered.leaves["model.provider"], "claude-subscription-directsdk-experimental")
                if "coding-plans" in recipes:
                    for plan in ("kimi", "glm", "alibaba"):
                        self.assertTrue(rendered.plan_decisions[plan].on, rendered.plan_decisions[plan].reason)
                    # A coding plan with its key is a fallback like any subscription plan.
                    self.assertIn("kimi-coding", self.providers(rendered))
                if "openrouter" in recipes:
                    self.assertTrue(rendered.plan_decisions["openrouter"].on)
                    # Pay per token: never a fallback for a role another plan leads.
                    self.assertNotIn("openrouter", self.providers(rendered))
                web = "web-search: on" in lines
                self.assertEqual(web, "perplexity-search" in recipes, lines)
                self.assertEqual(rendered.leaves.get("web.search_backend") == "perplexity", web)
                trusted = "trusted-unattended-work" in recipes
                self.assertEqual("trusted-unattended-approvals: on" in lines, trusted, lines)
                self.assertIn("doctrine-config: on", lines)
                for leaf in ("approvals.cron_mode", "approvals.single_query_mode"):
                    self.assertEqual(rendered.leaves[leaf], "approve" if trusted else "deny", leaf)
                self.assertEqual(rendered.leaves["approvals.unattended_mode"], "deny")
                blob = self.sd.dump_config(rendered)
                for value in env.values():
                    if "SECRET" in value:
                        self.assertNotIn(value, blob)

    def test_coding_plans_need_their_key_and_the_plan_endpoint(self) -> None:
        cases = {
            "no keys": ({}, {"kimi": "KIMI_API_KEY not set", "glm": "GLM_API_KEY not set",
                             "alibaba": "ALIBABA_CODING_PLAN_API_KEY not set"}),
            "metered endpoints": (dict(CODING_ENV, KIMI_BASE_URL="https://api.moonshot.ai/v1",
                                       GLM_BASE_URL="https://api.z.ai/api/paas/v4",
                                       ALIBABA_CODING_PLAN_BASE_URL="https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
                                  {p: "must name the plan endpoint" for p in ("kimi", "glm", "alibaba")}),
            "endpoint unset": ({k: v for k, v in CODING_ENV.items() if not k.endswith("_BASE_URL")},
                               {"kimi": "KIMI_BASE_URL must name", "glm": "GLM_BASE_URL must name"}),
        }
        for label, (env, off) in cases.items():
            with self.subTest(case=label):
                rendered, _, _ = self.render(["coding-plans"], env, claude=False)
                for plan, reason in off.items():
                    self.assertFalse(rendered.plan_decisions[plan].on, plan)
                    self.assertIn(reason, rendered.plan_decisions[plan].reason)
                off_providers = {self.sd.PLAN_PROVIDERS[p][0] for p in off}
                self.assertFalse(self.providers(rendered) & off_providers)
        # The Alibaba plan's own default endpoint needs no variable.
        rendered, _, _ = self.render(["coding-plans"], {"ALIBABA_CODING_PLAN_API_KEY": "k"}, claude=False)
        self.assertTrue(rendered.plan_decisions["alibaba"].on)
        self.assertEqual(rendered.leaves["model.provider"], "alibaba-coding-plan")

    def test_openrouter_leads_only_the_roles_that_name_it(self) -> None:
        rendered, _, _ = self.render(["openrouter"], OPENROUTER_ENV,
                                     agent_body="roles:\n  coding: openrouter\nvalues: {}\n")
        self.assertEqual(rendered.leaves["delegation.provider"], "openrouter")
        self.assertEqual(rendered.leaves["model.provider"], "claude-subscription-directsdk-experimental")
        main_chain = [m["provider"] for m in self.sd.role_route(rendered.config, "main")]
        self.assertNotIn("openrouter", main_chain)
        # Hermes' vision side task on `auto` falls through to OpenRouter when its
        # key exists; with OpenRouter on but not leading main, it is pinned to main.
        self.assertEqual(rendered.leaves["auxiliary.vision.provider"], "main")
        # OpenRouter leading main: vision follows main on Hermes' own auto.
        rendered, _, _ = self.render(["openrouter"], OPENROUTER_ENV, agent_body="primary_plan: openrouter\nvalues: {}\n")
        self.assertEqual(rendered.leaves["model.provider"], "openrouter")
        self.assertNotIn("auxiliary.vision.provider", rendered.leaves)
        # Without the recipe, or without its key, vision is left to Hermes.
        for recipes, env in (((), OPENROUTER_ENV), (["openrouter"], {}), (["coding-plans"], CODING_ENV)):
            with self.subTest(recipes=recipes, key=bool(env)):
                rendered, _, _ = self.render(recipes, env)
                self.assertNotIn("auxiliary.vision.provider", rendered.leaves)
        # With no subscription plan logged in, OpenRouter still is nobody's fallback.
        rendered, _, _ = self.render(["openrouter"], OPENROUTER_ENV, claude=False)
        self.assertNotIn("openrouter", self.providers(rendered))
        self.assertFalse(rendered.decisions["model-roles"].on)
        # Named as lead but without its key: the role uses the other plans, never OpenRouter.
        rendered, _, _ = self.render(["openrouter"], {}, agent_body="primary_plan: openrouter\nvalues: {}\n")
        self.assertFalse(rendered.plan_decisions["openrouter"].on)
        self.assertIn("OPENROUTER_API_KEY not set", rendered.plan_decisions["openrouter"].reason)
        self.assertNotIn("openrouter", self.providers(rendered))

    def test_opt_in_plans_need_their_recipe(self) -> None:
        for body, message in (("primary_plan: kimi\nvalues: {}\n", "must be one of"),
                              ("roles:\n  coding: openrouter\nvalues: {}\n", "must be one of")):
            with self.subTest(body=body), self.assertRaisesRegex(self.sd.DefaultsError, message):
                self.render(agent_body=body)

    def test_recipe_errors_are_refused(self) -> None:
        recipes = self.tmp / "recipes"
        (recipes / "evil").mkdir(parents=True)
        contract = json.loads(CONTRACT.read_text(encoding="utf-8"))["public_base"]["default_set"]
        cases = {
            "unknown recipe": (["nope"], None, "not a config recipe"),
            "a compose recipe": (["a2a"], None, "not a config recipe"),
            "a starter plan": (["evil"], "plans:\n  chatgpt: {main: [{provider: openai-codex, model: x}]}\n",
                               "not an opt-in plan"),
            "a foreign grant": (["evil"], "granted_providers: [anthropic]\nplans:\n"
                                "  openrouter: {main: [{provider: openrouter, model: x}]}\n",
                                "may only grant the providers of the plans it adds"),
            "a default it does not own": (["evil"], "defaults:\n  voice: {requires_env: [X]}\n",
                                          "not an opt-in default this recipe owns"),
            "an unknown key": (["evil"], "values:\n  terminal.cwd: /tmp\n", "may only set"),
        }
        for label, (names, body, message) in cases.items():
            with self.subTest(case=label):
                if body is not None:
                    (recipes / "evil" / "fleet-config.yaml").write_text(body, encoding="utf-8")
                doc = {"recipes": names, "granted_providers": [], "defaults": {"model-roles": {"plans": {}}}}
                source = recipes if names == ["evil"] else ROOT / "recipes"
                with self.assertRaisesRegex(self.sd.DefaultsError, message):
                    self.sd.apply_recipes(doc, contract, source)
        # Layering a recipe twice, or over a plan defaults.yaml already has, is not an override.
        doc = {"recipes": ["openrouter"], "defaults": {"model-roles": {"plans": {"openrouter": {}}}}}
        with self.assertRaisesRegex(self.sd.DefaultsError, "already configured"):
            self.sd.apply_recipes(doc, contract)
        doc = {"recipes": ["perplexity-search"], "defaults": {"web-search": {}}}
        with self.assertRaisesRegex(self.sd.DefaultsError, "already configured"):
            self.sd.apply_recipes(doc, contract)

    def test_an_agent_turns_a_layered_default_off_in_one_line(self) -> None:
        rendered, env, paths = self.render(["perplexity-search"], PERPLEXITY_ENV,
                                           agent_body="defaults:\n  web-search: false\nvalues: {}\n")
        self.assertFalse(rendered.decisions["web-search"].on)
        self.assertNotIn("web-perplexity", rendered.leaves["plugins.enabled"])
        lines, _ = self.sd.diagnose(rendered.config, env, CONTRACT, check_files=True, paths=paths)
        self.assertIn("web-search: off: turned off in this agent's config", lines)

    def test_trusted_unattended_work_changes_only_cron_and_single_query(self) -> None:
        starter, _, _ = self.render()
        rendered, env, paths = self.render(["trusted-unattended-work"])
        changed = {leaf for leaf in set(starter.leaves) | set(rendered.leaves)
                   if starter.leaves.get(leaf) != rendered.leaves.get(leaf)}
        self.assertEqual(changed, {"approvals.cron_mode", "approvals.single_query_mode", "_switchroom.recipes"})
        self.assertEqual(rendered.provenance["approvals.cron_mode"], "defaults.yaml defaults.trusted-unattended-approvals")
        self.assertEqual(rendered.leaves["approvals.mode"], "smart")
        # One line per agent to opt out: that agent keeps the doctrine's deny.
        off, env, paths = self.render(["trusted-unattended-work"],
                                      agent_body="defaults:\n  trusted-unattended-approvals: false\nvalues: {}\n")
        self.assertFalse(off.decisions["trusted-unattended-approvals"].on)
        for leaf in ("approvals.cron_mode", "approvals.single_query_mode", "approvals.unattended_mode"):
            self.assertEqual(off.leaves[leaf], "deny", leaf)
        lines, _ = self.sd.diagnose(off.config, env, CONTRACT, check_files=True, paths=paths)
        self.assertIn("trusted-unattended-approvals: off: turned off in this agent's config", lines)
        self.assertIn("doctrine-config: on", lines)

    def test_trusted_unattended_work_never_widens(self) -> None:
        # The default may set exactly cron_mode and single_query_mode to approve, whichever
        # order defaults.yaml lists it in; unattended_mode and every other leaf stay out of it.
        approve = "      approvals.cron_mode: approve\n      approvals.single_query_mode: approve\n"
        cases = {
            "unattended turns": approve + "      approvals.unattended_mode: approve\n",
            "a deny value": "      approvals.cron_mode: deny\n      approvals.single_query_mode: approve\n",
            "another leaf": approve + "      terminal.cwd: /tmp\n",
            "one leaf only": "      approvals.cron_mode: approve\n",
        }
        for label, values in cases.items():
            with self.subTest(case=label):
                config_dir = self.tmp / f"widen-{len(list(self.tmp.iterdir()))}"
                shutil.copytree(STARTER, config_dir)
                path = config_dir / "defaults.yaml"
                path.write_text(path.read_text(encoding="utf-8")
                                + "  trusted-unattended-approvals:\n    values:\n" + values, encoding="utf-8")
                with self.assertRaisesRegex(self.sd.DefaultsError, "trusted-unattended-approvals: may only set"):
                    self.render(config_dir=config_dir)
        # Listed by hand before the doctrine, it still wins over the doctrine's deny.
        config_dir = self.tmp / "by-hand"
        shutil.copytree(STARTER, config_dir)
        path = config_dir / "defaults.yaml"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("defaults:\n  doctrine-config:\n",
                                     "defaults:\n  trusted-unattended-approvals:\n    values:\n" + approve
                                     + "  doctrine-config:\n", 1), encoding="utf-8")
        rendered, _, _ = self.render(config_dir=config_dir)
        self.assertEqual(rendered.leaves["approvals.single_query_mode"], "approve")
        self.assertEqual(rendered.leaves["approvals.unattended_mode"], "deny")
        # Another default can still not take a doctrine leaf.
        pinned = "      gateway.multiplex_profiles: false\n"
        self.assertIn(pinned, text)
        path.write_text(text.replace(pinned, pinned + "      approvals.cron_mode: approve\n", 1), encoding="utf-8")
        with self.assertRaisesRegex(self.sd.DefaultsError, "already set by"):
            self.render(config_dir=config_dir)

    def test_each_recipe_has_docs_that_name_its_one_line_switch(self) -> None:
        guide = (RECIPES / "README.md").read_text(encoding="utf-8")
        for name, path in CONFIG_RECIPES.items():
            with self.subTest(recipe=name):
                readme = (path.parent / "README.md").read_text(encoding="utf-8")
                self.assertIn(f"recipes: [{name}]", readme)
                self.assertIn(f"recipes: [{name}]", path.read_text(encoding="utf-8"))
                self.assertIn(f"recipes: [{name}]", guide)

if __name__ == "__main__":
    unittest.main()
