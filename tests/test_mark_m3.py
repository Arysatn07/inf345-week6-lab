#!/usr/bin/env python3
"""Tests for mark_m3.py.

    python3 -m unittest discover -s tests -v        (from the wk06 folder)

No network and no Docker daemon are needed. The registry and the GitHub API
are replaced by the JSON fixtures in tests/fixtures/{registry,runs}; Docker is
replaced by FakeDocker, which starts a real HTTP server on the port the marker
asks for, so the /healthz polling code runs for real.

Every failing fixture is the passing repository with ONE thing changed, so a
failure can only come from that one thing.
"""
import contextlib
import http.server
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, ROOT)
import mark_m3 as M  # noqa: E402

M.HEALTHZ_SECONDS = 3            # the real marker waits 30 s; the fakes answer at once
REMOTE = "https://github.com/Aisha-K/Notes-API.git"     # mixed case on purpose
IMAGE = "ghcr.io/aisha-k/notes-api"


# ---------------------------------------------------------------- builders

def git(repo, *args, env=None):
    e = dict(os.environ, GIT_AUTHOR_NAME="Aisha", GIT_AUTHOR_EMAIL="aisha@example.com",
             GIT_COMMITTER_NAME="Aisha", GIT_COMMITTER_EMAIL="aisha@example.com")
    e.update(env or {})
    subprocess.run(["git", *args], cwd=repo, env=e, check=True, capture_output=True)


def make_repo(test, base="good-python", mutate=None, date="2026-10-24T10:00:00+05:00",
              extra=None):
    """Copy a fixture repo, apply one change, commit it. Returns (path, sha)."""
    tmp = tempfile.mkdtemp(prefix="m3test-")
    test.addCleanup(shutil.rmtree, tmp, True)
    repo = os.path.join(tmp, "repo")
    shutil.copytree(os.path.join(FIX, "repos", base), repo)
    if mutate:
        mutate(repo)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "M3", env={"GIT_AUTHOR_DATE": date,
                                                "GIT_COMMITTER_DATE": date})
    for when, change in (extra or []):
        change(repo)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "later", env={"GIT_AUTHOR_DATE": when,
                                                       "GIT_COMMITTER_DATE": when})
    git(repo, "remote", "add", "origin", REMOTE)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True,
                         text=True, check=True).stdout.strip()
    return repo, sha


def put(path, text):
    with open(path, "w") as fh:
        fh.write(text)


def edit(relpath, old, new, count=1):
    def f(repo):
        p = os.path.join(repo, relpath)
        s = M.read_text(p)
        assert old in s, f"fixture text not found in {relpath}: {old!r}"
        with open(p, "w") as fh:
            fh.write(s.replace(old, new, count))
    return f


def write(relpath, text):
    def f(repo):
        p = os.path.join(repo, relpath)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)
    return f


def delete(relpath):
    return lambda repo: os.remove(os.path.join(repo, relpath))


def both(*fs):
    def f(repo):
        for g in fs:
            g(repo)
    return f


def load(path):
    with open(path) as f:
        return json.load(f)


def fill(obj, sha):
    s = (json.dumps(obj).replace("{{SHA}}", sha).replace("{{SHORT12}}", sha[:12])
         .replace("{{SHORT}}", sha[:7]))
    return json.loads(s)


class FakeRegistry:
    """Answers like ghcr.io, from a fixture. Records what it was asked."""

    def __init__(self, name, sha):
        self.data = fill(load(os.path.join(FIX, "registry", name + ".json")), sha)
        self.pages = list(self.data.get("tags", []))
        self.calls = []

    @staticmethod
    def answer(entry):
        body = entry.get("body", {})
        raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        return entry.get("status"), {k.lower(): v for k, v in entry.get("headers", {}).items()}, raw

    def get(self, url, headers=None):
        self.calls.append((url, dict(headers or {})))
        if "/token?" in url:
            return self.answer(self.data["token"])
        if "/tags/list" in url:
            return self.answer(self.pages.pop(0) if self.pages else {"status": 404})
        if "/manifests/" in url:
            tag = url.rsplit("/manifests/", 1)[1]
            table = self.data.get("manifests", {})
            return self.answer(table.get(tag, table.get("*", {"status": 404})))
        return None, {}, b"unexpected URL " + url.encode()


def runs(name, sha):
    return fill(load(os.path.join(FIX, "runs", name + ".json")), sha)


class FakeDocker:
    """Stands in for the docker CLI. start() serves /healthz on the port asked for."""

    def __init__(self, mode="ok", size=180_000_000):
        self.mode, self.sz, self.srv, self.pulled = mode, size, None, None

    def pull(self, ref):
        self.pulled = ref
        if self.mode == "pull_denied":
            return False, f"Error response from daemon: Head \"https://{ref}\": denied"
        return True, ""

    def size(self, ref):
        return self.sz

    def start(self, ref, port):
        if self.mode == "crash":
            return False, "exec /usr/local/bin/python3: exec format error"
        code = 200 if self.mode == "ok" else 500

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(code if self.path == "/healthz" else 404)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):
                pass

        self.srv = http.server.HTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return True, "c0ffee"

    def logs(self, cid):
        return "Traceback (most recent call last): ... KeyError: 'DATABASE_URL'", ""

    def kill(self, cid):
        if self.srv:
            self.srv.shutdown()
            self.srv.server_close()


def mark(repo, sha, registry="public-with-sha", run_file="green", docker="ok",
         offline=False, at_deadline=False, size=180_000_000):
    reg = FakeRegistry(registry, sha) if registry else None
    dk = FakeDocker(docker, size) if docker else None
    ctx = M.build_ctx(repo, "Aisha-K/Notes-API", at_deadline=at_deadline, offline=offline,
                      registry_get=reg.get if reg else None,
                      runs=runs(run_file, sha) if run_file else None,
                      runs_note="fixture" if run_file else "not available in the test",
                      docker=dk)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = M.mark(ctx, as_json=True)
    rep = json.loads(out.getvalue())
    rep["exit"] = code
    rep["_registry"], rep["_docker"], rep["_ctx"] = reg, dk, ctx
    return rep


def block(rep, name):
    for b in rep["blocks"]:
        if b["name"] == name:
            return b
    return None


# ================================================================== tests

class Passing(unittest.TestCase):

    def test_the_lab_workflow_scores_100(self):
        repo, sha = make_repo(self)
        rep = mark(repo, sha)
        self.assertEqual(rep["score"], 100, json.dumps(rep["blocks"], indent=1))
        self.assertEqual(rep["exit"], 0)
        self.assertFalse(rep["capped"])
        self.assertEqual(rep["image"], IMAGE)                  # lowercased
        self.assertIn(sha[:7], block(rep, "published")["detail"])
        self.assertIn("sha256:5c1e04b7", block(rep, "published")["detail"])
        self.assertTrue(rep["_docker"].pulled.endswith(":" + sha))   # the SHA tag, not latest

    def test_registry_is_read_anonymously(self):
        repo, sha = make_repo(self)
        rep = mark(repo, sha)
        urls = [u for u, _ in rep["_registry"].calls]
        self.assertTrue(urls[0].startswith("https://ghcr.io/token?"))
        self.assertIn("repository%3Aaisha-k%2Fnotes-api%3Apull", urls[0])
        # the only Authorization ever sent is the anonymous bearer token ghcr.io issued
        sent = {h.get("Authorization") for _, h in rep["_registry"].calls} - {None}
        self.assertEqual(sent, {"Bearer djE6YWlzaGEtay9ub3Rlcy1hcGk6YW5vbnltb3Vz"})

    def test_short_sha_tag_across_two_pages(self):
        repo, sha = make_repo(self)
        rep = mark(repo, sha, registry="short-sha-paged")
        self.assertEqual(block(rep, "published")["points"], 25, rep["blocks"])
        self.assertTrue(rep["_docker"].pulled.endswith(":sha-" + sha[:12]))
        urls = [u for u, _ in rep["_registry"].calls]
        self.assertTrue(any("last=latest" in u for u in urls))      # followed the Link header

    def test_pull_by_the_same_request_docker_makes(self):
        repo, sha = make_repo(self)
        rep = mark(repo, sha)
        urls = [u for u, _ in rep["_registry"].calls]
        self.assertEqual(urls[1], f"https://ghcr.io/v2/aisha-k/notes-api/manifests/{sha}")
        self.assertFalse(any("/tags/list" in u for u in urls))      # not needed when found
        accept = rep["_registry"].calls[1][1]["Accept"]
        self.assertIn("application/vnd.oci.image.index.v1+json", accept)

    def test_image_without_amd64(self):
        repo, sha = make_repo(self)
        b = block(mark(repo, sha, registry="arm-only"), "published")
        self.assertEqual(b["points"], 0)
        self.assertIn("linux/amd64", b["detail"])

    def test_offline_checks_only_the_files(self):
        repo, sha = make_repo(self)
        rep = mark(repo, sha, registry=None, run_file=None, docker=None, offline=True)
        self.assertEqual(rep["score"], 50)
        self.assertEqual(rep["checked_out_of"], 50)
        self.assertEqual({s["name"] for s in rep["skipped"]}, {"published", "it runs"})
        self.assertEqual(rep["exit"], 1)                 # 100 is only possible with evidence

    def test_no_network_skips_instead_of_failing(self):
        repo, sha = make_repo(self)
        rep = mark(repo, sha, registry="unreachable")
        self.assertIn("published", {s["name"] for s in rep["skipped"]})
        self.assertEqual(block(rep, "it runs")["points"], 25)   # falls back to :<sha>

    def test_run_history_unavailable_is_a_note_not_a_zero(self):
        repo, sha = make_repo(self)
        rep = mark(repo, sha, run_file=None)
        self.assertEqual(block(rep, "published")["points"], 25)
        self.assertTrue(any("run history not checked" in n for n in rep["notes"]))

    def test_github_docs_style_env_registry(self):
        """GitHub's own example: registry: ${{ env.REGISTRY }}."""
        repo, sha = make_repo(self, mutate=both(
            edit(".github/workflows/ci.yml", "permissions:\n  contents: read\n",
                 "permissions:\n  contents: read\n\nenv:\n  REGISTRY: ghcr.io\n"),
            edit(".github/workflows/ci.yml", "          registry: ghcr.io\n",
                 "          registry: ${{ env.REGISTRY }}\n")))
        self.assertEqual(block(mark(repo, sha), "pipeline")["points"], 25)

    def test_go_multistage_distroless_nonroot(self):
        df = ("FROM golang:1.27 AS build\nWORKDIR /src\nCOPY go.* ./\n"
              "RUN go mod download\nCOPY . .\nRUN CGO_ENABLED=0 go build -o /out/server .\n\n"
              "FROM gcr.io/distroless/static-debian13:nonroot\n"
              "COPY --from=build /out/server /server\nENV PORT=8080\n"
              "ENTRYPOINT [\"/server\"]\n")
        repo, sha = make_repo(self, mutate=write("Dockerfile", df))
        b = block(mark(repo, sha), "image hygiene")
        self.assertEqual(b["points"], 25, b)
        self.assertIn("nonroot", b["detail"])

    def test_arg_before_from_is_legal_and_resolved(self):
        df = "ARG PYTHON=3.13\nFROM python:${PYTHON}-slim\nWORKDIR /app\nCOPY src/ ./src/\nUSER 1000\n"
        repo, sha = make_repo(self, mutate=write("Dockerfile", df))
        rep = mark(repo, sha)
        self.assertTrue(rep["gates"][0]["ok"])
        self.assertEqual(block(rep, "image hygiene")["points"], 25)

    def test_user_inherited_from_an_earlier_stage(self):
        df = ("FROM python:3.13-slim AS base\nUSER 1000\n\nFROM base AS final\n"
              "WORKDIR /app\nCOPY src/ ./src/\nCMD [\"python3\", \"src/server.py\"]\n")
        repo, sha = make_repo(self, mutate=write("Dockerfile", df))
        self.assertEqual(block(mark(repo, sha), "image hygiene")["points"], 25)

    def test_plain_docker_commands_instead_of_actions(self):
        wf = M.read_text(os.path.join(FIX, "workflow-plain-docker.yml"))
        repo, sha = make_repo(self, mutate=write(".github/workflows/ci.yml", wf))
        rep = mark(repo, sha)
        self.assertTrue(all(g["ok"] for g in rep["gates"]), rep["gates"])
        self.assertEqual(block(rep, "pipeline")["points"], 25, block(rep, "pipeline"))

    def test_at_deadline_marks_the_last_commit_before_it(self):
        late = edit("README.md", "A small notes API.", "Pushed on Monday.")
        repo, head = make_repo(self, extra=[("2026-10-26T09:00:00+05:00", late)])
        before = subprocess.run(["git", "rev-parse", "HEAD~1"], cwd=repo, capture_output=True,
                                text=True).stdout.strip()
        rep = mark(repo, before, at_deadline=True)
        self.assertEqual(rep["commit"]["sha"], before)
        self.assertEqual(rep["score"], 100, rep["blocks"])

    def test_at_deadline_reads_the_files_of_the_deadline_commit(self):
        # A push after the deadline that breaks the Dockerfile must not cost marks...
        late = write("Dockerfile", "FROM golang:1.27\nWORKDIR /app\nCOPY . .\n"
                                   "CMD [\"go\", \"run\", \".\"]\n")
        repo, head = make_repo(self, extra=[("2026-10-26T09:00:00+05:00", late)])
        before = subprocess.run(["git", "rev-parse", "HEAD~1"], cwd=repo, capture_output=True,
                                text=True).stdout.strip()
        rep = mark(repo, before, at_deadline=True)
        self.assertEqual(rep["commit"]["sha"], before)
        self.assertEqual(block(rep, "image hygiene")["points"], 25, block(rep, "image hygiene"))
        # ...and the student's working tree is left exactly as it was.
        status = subprocess.run(["git", "status", "--porcelain"], cwd=repo,
                                capture_output=True, text=True).stdout
        self.assertEqual(status, "")
        self.assertIn("golang", M.read_text(os.path.join(repo, "Dockerfile")))

    def test_at_deadline_ignores_a_late_fix(self):
        # ...and a late push that fixes a broken Dockerfile must not earn them either.
        broken = write("Dockerfile", "FROM python:3.14-slim\nWORKDIR /app\nCOPY src/ ./src/\n"
                                     "CMD [\"python3\", \"src/server.py\"]\n")   # no USER
        fixed = write("Dockerfile", M.read_text(os.path.join(FIX, "repos", "good-python",
                                                             "Dockerfile")))
        repo, head = make_repo(self, mutate=broken,
                               extra=[("2026-10-26T09:00:00+05:00", fixed)])
        before = subprocess.run(["git", "rev-parse", "HEAD~1"], cwd=repo, capture_output=True,
                                text=True).stdout.strip()
        late_rep = mark(repo, before, at_deadline=True)
        self.assertLess(block(late_rep, "image hygiene")["points"], 25,
                        block(late_rep, "image hygiene"))

    def test_placeholder_credentials_are_allowed(self):
        repo, sha = make_repo(self, mutate=write(".env.example",
                                                 'API_KEY="your_api_key_here"\n'))
        self.assertTrue(mark(repo, sha)["gates"][1]["ok"])


class Gates(unittest.TestCase):

    def assertCapped(self, rep, gate):
        self.assertTrue(rep["capped"])
        self.assertEqual(rep["score"], 0)
        self.assertEqual(rep["exit"], 1)
        failed = [g["name"] for g in rep["gates"] if not g["ok"]]
        self.assertIn(gate, failed, rep["gates"])

    def test_no_dockerfile(self):
        repo, sha = make_repo(self, mutate=delete("Dockerfile"))
        self.assertCapped(mark(repo, sha), "dockerfile")

    def test_credential_deleted_but_still_in_history(self):
        key = 'AWS_SECRET = "AKIA' + 'QZ7XK2MN4PL8RT3W"\n'
        add = write("src/config.py", key)
        repo, sha = make_repo(self, mutate=add,
                              extra=[("2026-10-24T11:00:00+05:00", delete("src/config.py"))])
        rep = mark(repo, sha)
        self.assertCapped(rep, "no credentials")
        self.assertIn("AWS access key id", rep["gates"][1]["detail"])

    def test_credential_baked_into_env(self):
        repo, sha = make_repo(self, mutate=edit(
            "Dockerfile", "ENV PORT=8080", "ENV PORT=8080\nENV DB_PASSWORD=s3cr3t-Pa55w0rd-prod"))
        self.assertCapped(mark(repo, sha), "no credentials")

    def test_a_workflow_that_only_tests(self):
        def cut(repo):
            p = os.path.join(repo, ".github/workflows/ci.yml")
            s = M.read_text(p)
            put(p, s[:s.index("  publish:")])
        repo, sha = make_repo(self, mutate=cut)
        rep = mark(repo, sha)
        self.assertCapped(rep, "CI publishes")
        self.assertIn("not one you push from your laptop", rep["gates"][2]["detail"])

    def test_workflow_is_not_valid_yaml(self):
        repo, sha = make_repo(self, mutate=edit(".github/workflows/ci.yml",
                                                "    needs: test\n", "    needs: [test\n"))
        self.assertCapped(mark(repo, sha), "CI publishes")


class Published(unittest.TestCase):

    def test_private_package(self):
        for fixture in ("private", "private-token-ok"):
            with self.subTest(fixture=fixture):
                repo, sha = make_repo(self)
                rep = mark(repo, sha, registry=fixture, docker="pull_denied")
                b = block(rep, "published")
                self.assertEqual(b["points"], 0)
                self.assertIn("Change visibility", b["detail"])
                self.assertIn("Is the package public?", block(rep, "it runs")["detail"])
                self.assertEqual(rep["score"], 50)

    def test_commit_never_pushed(self):
        repo, sha = make_repo(self)
        b = block(mark(repo, sha, registry="public-latest-only"), "published")
        self.assertEqual(b["points"], 0)
        self.assertIn(f"no tag names commit {sha[:7]}", b["detail"])
        self.assertIn("latest", b["detail"])

    def test_red_run(self):
        repo, sha = make_repo(self)
        b = block(mark(repo, sha, run_file="red"), "published")
        self.assertEqual(b["points"], 0)
        self.assertIn("'failure'", b["detail"])

    def test_no_run_for_this_commit(self):
        repo, sha = make_repo(self)
        b = block(mark(repo, sha, run_file="other-sha"), "published")
        self.assertEqual(b["points"], 0)
        self.assertIn("not built by CI", b["detail"])

    def test_late_run_is_reported_not_penalised(self):
        repo, sha = make_repo(self)
        rep = mark(repo, sha, run_file="late")
        self.assertEqual(rep["score"], 100)
        self.assertTrue(any("after the deadline" in n for n in rep["notes"]), rep["notes"])


class Pipeline(unittest.TestCase):

    def assertPipeline0(self, mutate, expect):
        repo, sha = make_repo(self, mutate=mutate)
        b = block(mark(repo, sha), "pipeline")
        self.assertEqual(b["points"], 0, b)
        self.assertIn(expect, b["detail"])
        return b

    def test_no_packages_write(self):
        self.assertPipeline0(edit(".github/workflows/ci.yml",
                                  "      packages: write  # push the image to ghcr.io\n", ""),
                             "does not grant packages: write")

    def test_write_all(self):
        self.assertPipeline0(edit(".github/workflows/ci.yml", "permissions:\n  contents: read\n",
                                  "permissions: write-all\n"), "write-all")

    def test_personal_access_token(self):
        self.assertPipeline0(edit(".github/workflows/ci.yml", "secrets.GITHUB_TOKEN",
                                  "secrets.CR_PAT"), "secrets.CR_PAT")

    def test_publishes_from_pull_requests(self):
        self.assertPipeline0(edit(".github/workflows/ci.yml",
                                  "    if: github.event_name == 'push'\n", ""),
                             "would push from a pull request")

    def test_does_not_wait_for_tests(self):
        self.assertPipeline0(edit(".github/workflows/ci.yml", "    needs: test\n", ""),
                             "wait for your tests")

    def test_no_scan(self):
        def cut(repo):
            p = os.path.join(repo, ".github/workflows/ci.yml")
            s = M.read_text(p)
            a = s.index("      - name: Scan")
            put(p, s[:a] + s[s.index("      - name: Log in to ghcr.io"):])
        self.assertPipeline0(cut, "no vulnerability scan before the push")

    def test_scan_that_cannot_fail(self):
        self.assertPipeline0(edit(".github/workflows/ci.yml", '          exit-code: "1"\n', ""),
                             "can never fail the build")

    def test_scan_after_push(self):
        def move(repo):
            p = os.path.join(repo, ".github/workflows/ci.yml")
            s = M.read_text(p)
            a, b = s.index("      - name: Scan"), s.index("      - name: Log in to ghcr.io")
            scan = s[a:b]
            put(p, s[:a] + s[b:].rstrip("\n") + "\n\n" + scan.rstrip("\n") + "\n")
        self.assertPipeline0(move, "AFTER it is pushed")

    def test_third_party_action_on_a_tag(self):
        b = self.assertPipeline0(
            edit(".github/workflows/ci.yml",
                 "aquasecurity/trivy-action@ed142fd0673e97e23eac54620cfb913e5ce36c25 # v0.36.0",
                 "aquasecurity/trivy-action@v0.36.0"),
            "aquasecurity/trivy-action@v0.36.0 is a third-party action on a tag")
        self.assertIn("Trivy, March 2026", b["detail"])

    def test_first_party_action_on_a_tag_is_fine(self):
        # the lab workflow itself uses actions/checkout@v7 and actions/setup-python@v7
        repo, sha = make_repo(self)
        wf = M.read_text(os.path.join(repo, ".github/workflows/ci.yml"))
        self.assertIn("actions/checkout@v7", wf)
        self.assertEqual(block(mark(repo, sha), "pipeline")["points"], 25)

    def test_docker_action_on_a_tag(self):
        self.assertPipeline0(edit(
            ".github/workflows/ci.yml",
            "docker/setup-buildx-action@f87e5991a6d7451dcb8d9637bfbc97413f497069 # v4.4.1",
            "docker/setup-buildx-action@v4"), "docker/setup-buildx-action@v4 is a third-party")

    def test_action_on_a_branch(self):
        self.assertPipeline0(
            edit(".github/workflows/ci.yml",
                 "actions/setup-python@v7",
                 "actions/setup-python@main"),
            "follows a branch")


class Hygiene(unittest.TestCase):

    def assertHygiene0(self, mutate, expect):
        repo, sha = make_repo(self, mutate=mutate)
        b = block(mark(repo, sha), "image hygiene")
        self.assertEqual(b["points"], 0, b)
        self.assertIn(expect, b["detail"])

    def test_runs_as_root(self):
        self.assertHygiene0(edit("Dockerfile", "USER 1000:1000\n", ""), "runs as root")

    def test_user_root_explicitly(self):
        self.assertHygiene0(edit("Dockerfile", "USER 1000:1000", "USER root:root"), "is root")

    def test_user_zero(self):
        self.assertHygiene0(edit("Dockerfile", "USER 1000:1000", "USER 0"), "is root")

    def test_untagged_base(self):
        self.assertHygiene0(edit("Dockerfile", "FROM python:3.14-slim", "FROM python"),
                            "means python:latest")

    def test_latest_base(self):
        self.assertHygiene0(edit("Dockerfile", "FROM python:3.14-slim", "FROM python:latest"),
                            "latest is not a version")

    def test_no_dockerignore(self):
        self.assertHygiene0(delete(".dockerignore"), "no .dockerignore")

    def test_dockerignore_forgets_env(self):
        self.assertHygiene0(write(".dockerignore", ".git\n__pycache__/\n"),
                            ".dockerignore does not exclude .env")

    def test_dockerignore_reincludes_git(self):
        self.assertHygiene0(write(".dockerignore", "*\n!src/\n!.git\n.env\n"),
                            ".dockerignore does not exclude .git")

    def test_go_single_stage_ships_the_toolchain(self):
        """Week 5, DEMO 5 'before': one stage, so the Go toolchain is in the image."""
        df = ("FROM golang:1.27\nWORKDIR /src\nCOPY go.* ./\nRUN go mod download\n"
              "COPY . .\nRUN CGO_ENABLED=0 go build -o /out/server .\nUSER 1000:1000\n"
              "CMD [\"/out/server\"]\n")
        self.assertHygiene0(write("Dockerfile", df), "golang toolchain ships")

    def test_final_stage_built_from_the_build_stage(self):
        df = ("FROM golang:1.27 AS build\nWORKDIR /src\nCOPY . .\n"
              "RUN CGO_ENABLED=0 go build -o /out/server .\n\nFROM build\nUSER 1000\n"
              "CMD [\"/out/server\"]\n")
        self.assertHygiene0(write("Dockerfile", df), "FROM golang:1.27")

    def test_java_jdk_in_the_final_stage(self):
        df = ("FROM eclipse-temurin:25-jdk\nWORKDIR /app\nCOPY src/ src/\n"
              "RUN javac -d /app src/Server.java\nUSER 1000:1000\n"
              "CMD [\"java\", \"-cp\", \"/app\", \"Server\"]\n")
        self.assertHygiene0(write("Dockerfile", df), "a JDK, compiler included")

    def test_java_two_stages_jdk_then_jre_passes(self):
        """The Week 5 brief's Java Dockerfile, verbatim."""
        df = ("FROM eclipse-temurin:25-jdk AS build\nWORKDIR /src\nCOPY src/ src/\n"
              "RUN javac -d /out src/Server.java\n\nFROM eclipse-temurin:25-jre\n"
              "WORKDIR /app\nCOPY --from=build /out/ /app/\nENV PORT=8080\nEXPOSE 8080\n"
              "USER 1000:1000\nCMD [\"java\", \"-cp\", \"/app\", \"Server\"]\n")
        repo, sha = make_repo(self, mutate=write("Dockerfile", df))
        b = block(mark(repo, sha), "image hygiene")
        self.assertEqual(b["points"], 25, b)

    def test_copy_before_install(self):
        df = ("FROM python:3.13-slim\nWORKDIR /app\nCOPY . .\n"
              "RUN pip install --no-cache-dir -r requirements.txt\nUSER 1000\n")
        self.assertHygiene0(both(write("Dockerfile", df), write("requirements.txt", "")),
                            "COPY . comes before the dependency install")


class ItRuns(unittest.TestCase):

    def test_too_big(self):
        repo, sha = make_repo(self)
        b = block(mark(repo, sha, size=1_020_000_000), "it runs")
        self.assertEqual(b["points"], 0)
        self.assertIn("1020 MB", b["detail"])

    def test_healthz_never_200(self):
        repo, sha = make_repo(self)
        b = block(mark(repo, sha, docker="no_healthz"), "it runs")
        self.assertEqual(b["points"], 0)
        self.assertIn("KeyError", b["detail"])

    def test_container_will_not_start(self):
        repo, sha = make_repo(self)
        b = block(mark(repo, sha, docker="crash"), "it runs")
        self.assertEqual(b["points"], 0)
        self.assertIn("exec format error", b["detail"])


class Helpers(unittest.TestCase):

    def test_dockerignore_matching(self):
        ex = M.dockerignore_excludes
        self.assertTrue(ex(".git\n", ".git"))
        self.assertTrue(ex("/.git/\n", ".git"))
        self.assertTrue(ex("**/.git\n", ".git"))
        self.assertTrue(ex(".git*\n", ".git"))
        self.assertTrue(ex("*.env\n", ".env"))
        self.assertTrue(ex(".env*\n", ".env"))
        self.assertTrue(ex("*\n!src\n", ".git"))
        self.assertFalse(ex("*\n!.env\n", ".env"))
        self.assertFalse(ex("# .git\nnode_modules\n", ".git"))
        self.assertFalse(ex("", ".env"))

    def test_image_tag(self):
        self.assertEqual(M.image_tag("python"), ("none", None))
        self.assertEqual(M.image_tag("python:3.13-slim"), ("tag", "3.13-slim"))
        self.assertEqual(M.image_tag("localhost:5000/notes"), ("none", None))
        self.assertEqual(M.image_tag("localhost:5000/notes:v1"), ("tag", "v1"))
        self.assertEqual(M.image_tag("python@sha256:ab12")[0], "digest")
        self.assertEqual(M.image_tag("python:3.13-slim@sha256:ab12")[0], "digest")

    def test_resolve_args(self):
        g = {"PY": "3.13", "EMPTY": ""}
        self.assertEqual(M.resolve_args("python:${PY}-slim", g), "python:3.13-slim")
        self.assertEqual(M.resolve_args("python:$PY", g), "python:3.13")
        self.assertEqual(M.resolve_args("python:${NOPE:-3.12}", g), "python:3.12")
        self.assertEqual(M.resolve_args("python:${EMPTY:-3.11}", g), "python:3.11")
        self.assertEqual(M.resolve_args("x:${NOPE}", g), "x:${NOPE}")

    def test_sha_tags(self):
        sha = "3f9c2e1d4b5a69788796a5b4c3d2e1f0a9b8c7d6"
        tags = ["latest", sha, "sha-3f9c2e1", "3f9c2e", "sha-deadbee", "v1.2.0"]
        self.assertEqual(M.sha_tags(tags, sha), [sha, "sha-3f9c2e1"])

    def test_heredoc_run_is_parsed(self):
        df = ("FROM python:3.13-slim\nRUN <<EOF\npip install -r requirements.txt\nEOF\n"
              "COPY . .\nUSER 1000\n")
        instrs, stages, _ = M.parse_dockerfile(df)
        self.assertEqual([i for i, _, _ in instrs], ["FROM", "RUN", "COPY", "USER"])
        self.assertIn("pip install", instrs[1][1])

    def test_continuations_and_comments(self):
        df = ("# syntax comment\nFROM --platform=linux/amd64 python:3.13-slim AS app\n"
              "RUN apt-get update && \\\n    # a comment inside\n    apt-get install -y curl\n")
        instrs, stages, _ = M.parse_dockerfile(df)
        self.assertEqual(stages, [{"image": "python:3.13-slim", "name": "app"}])
        self.assertIn("apt-get install -y curl", instrs[1][1])

    def test_toolchain_problem(self):
        for ref in ("golang:1.27", "docker.io/library/maven:3.9-eclipse-temurin-25",
                    "eclipse-temurin:25", "eclipse-temurin:25-jdk-noble", "rust:1.90-slim"):
            self.assertIsNotNone(M.toolchain_problem(ref), ref)
        for ref in ("python:3.14-slim", "node:24-slim", "eclipse-temurin:25-jre",
                    "gcr.io/distroless/static-debian13:nonroot", "ghcr.io/me/golang-app:1",
                    "scratch", "${BASE}"):
            self.assertIsNone(M.toolchain_problem(ref), ref)

    def test_deadline_in_utc(self):
        self.assertEqual(M.DEADLINE_UTC, "2026-10-25T18:59:59Z")

    def test_repo_slug(self):
        self.assertEqual(M.repo_slug("https://github.com/Aisha-K/Notes-API.git"), "Aisha-K/Notes-API")
        self.assertEqual(M.repo_slug("git@github.com:aisha/notes"), "aisha/notes")
        self.assertEqual(M.repo_slug("https://github.com/a/b/"), "a/b")


class RealDockerCommands(unittest.TestCase):
    """The real Docker class always asks for linux/amd64 (Apple Silicon laptops)."""

    def test_pull_and_run_name_the_platform(self):
        calls = []
        real_run = M.run
        M.run = lambda cmd, **kw: (calls.append(cmd), (0, "cid\n", ""))[1]
        try:
            dk = M.Docker()
            self.assertTrue(dk.pull("ghcr.io/a/b:sha")[0])
            self.assertTrue(dk.start("ghcr.io/a/b:sha", 9123)[0])
        finally:
            M.run = real_run
        pull, start = calls
        self.assertEqual(pull[:2], ["docker", "pull"])
        self.assertIn("--platform", pull)
        self.assertEqual(pull[pull.index("--platform") + 1], "linux/amd64")
        self.assertEqual(start[:2], ["docker", "run"])
        self.assertEqual(start[start.index("--platform") + 1], "linux/amd64")
        self.assertEqual(start[-1], "ghcr.io/a/b:sha")


if __name__ == "__main__":
    unittest.main(verbosity=2)
