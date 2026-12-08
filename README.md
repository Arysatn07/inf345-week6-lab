# INF 345 — Week 6 practice: your image, published by CI

**Tuesday 20 October · Group A 12:30 · Group B 13:30 · online, on your own laptop**

**M3 is due Sunday 25 October, 23:59** (Almaty time, judged by commit time). The
marker, `mark_m3.py`, is in this repository. It is the rubric: run it on yourself as
often as you like.

**At the end you will have** a pipeline that builds your image from every commit on
`main`, tests it, scans it, and publishes it to `ghcr.io/<you>/<your-project>`
tagged with the commit SHA — a public image anyone can pull and run.

Compose is the stretch goal at the end. It is not marked.

---

## Before the lab: do this at home

Tuesday's fifty minutes are for publishing, not for fixing Week 4 or Week 5.

1. **Your M2 pipeline is green on `main`.** Open your repository → **Actions**. The
   newest run on `main` has a green tick. If not, fix it first: the publish job waits
   for your tests.
2. **Your Week 5 `Dockerfile` and `.dockerignore` are committed on `main`**, and the
   image builds — on your laptop (`docker build -t app:dev .`), or in the Week 5
   `image.yml` run on GitHub.
3. **Python and PyYAML, for the marker.** On Windows, use the Ubuntu (WSL) terminal.
   ```bash
   python3 --version                     # 3.9 or newer
   python3 -c "import yaml" && echo ok   # prints ok if PyYAML is there
   ```
   If the second line fails: on Ubuntu or WSL, `sudo apt install python3-yaml`
   (plain `pip install pyyaml` there says *externally-managed-environment*). On macOS,
   `python3 -m pip install --user pyyaml`.
4. **Download the marker:**
   ```bash
   curl -fsSLO https://raw.githubusercontent.com/inf345/inf345-week6-lab/main/mark_m3.py
   ```
5. **Optional: Docker.** You do not need Docker on your laptop for M3: GitHub's
   machine builds and publishes the image. With Docker you can also pull and run it,
   and the marker can check its last block locally.

---

## Step 1 — One line at the top of your workflow

Open `.github/workflows/ci.yml` (your M2 workflow). Find the `concurrency:` block and
change its second line:

```yaml
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
```

**Why:** `cancel-in-progress: true` cancels an older run when you push again. For a
pull request that is what you want. On `main`, the run may be halfway through
publishing your image, and cancelling it there leaves you with no image for that
commit. Now only pull-request runs cancel each other.

If you still have `.github/workflows/image.yml` from Week 5, delete it. The publish job
below does the same build and smoke test, so two builds on every push would only waste
minutes:

```bash
git rm .github/workflows/image.yml
```

## Step 2 — Paste the publish job, and fill the seven blanks

Work on a branch, as always:

```bash
git switch main && git pull
git switch -c publish
```

Paste this at the **end** of `ci.yml`, **below your test job**, at the same
indentation as `test:` (two spaces). Then fill the seven `____` blanks yourself. Each
blank is one decision from Monday's lecture; the comment next to it is the question.

```yaml
  publish:
    name: Build, scan and publish the image
    needs: ____                    # 1. the id of your test job: publish only after the tests pass
    if: github.event_name == '____'   # 2. the only event allowed to publish (never a pull request)
    runs-on: ubuntu-24.04
    permissions:
      contents: read               # check out the code
      packages: ____               # 3. what must the token be allowed to do to packages?
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false

      - name: Name the image in lowercase - registries require it
        run: echo "IMAGE=ghcr.io/${GITHUB_REPOSITORY,,}" >> "$GITHUB_ENV"

      - uses: docker/setup-buildx-action@f87e5991a6d7451dcb8d9637bfbc97413f497069 # v4.4.1

      - name: Build the image - it stays on the runner for now
        uses: docker/build-push-action@c3c9e263c25d99ce0380d002d59b67737d91b0dc # v7.4.0
        with:
          context: .
          load: true
          tags: ${{ env.IMAGE }}:${{ github.sha }}
          cache-from: type=gha
          cache-to: type=gha,mode=max

      - name: Smoke test - run it on port 9123 and call /healthz
        run: |
          docker run -d --name app -e PORT=____ -p 9123:9123 "$IMAGE:$GITHUB_SHA"   # 4. the port your app must listen on INSIDE
          curl --fail --silent --show-error --retry 15 --retry-delay 1 --retry-all-errors http://localhost:9123/healthz

      - name: Show the container's output if anything failed
        if: failure()
        run: docker logs app || true

      - name: Scan - fail on critical vulnerabilities that have a fix
        uses: aquasecurity/trivy-action@ed142fd0673e97e23eac54620cfb913e5ce36c25 # v0.36.0
        with:
          image-ref: ${{ env.IMAGE }}:${{ github.sha }}
          cache-dir: ${{ runner.temp }}/trivy   # keeps Trivy's database out of your build context
          severity: CRITICAL
          ignore-unfixed: true
          exit-code: "____"          # 5. the exit code that makes this step fail

      - name: Log in to ghcr.io
        uses: docker/login-action@dbcb813823bdd20940b903addbd779551569679f # v4.6.0
        with:
          registry: ghcr.io
          username: ${{ github.actor }}
          password: ${{ ____ }}      # 6. the token GitHub creates for this job - not a password of yours

      - name: Push - tagged with the commit SHA, and latest
        uses: docker/build-push-action@c3c9e263c25d99ce0380d002d59b67737d91b0dc # v7.4.0
        with:
          context: .
          push: true
          # 7. in the first tag below: the commit being built - the tag M3 looks for
          tags: |
            ${{ env.IMAGE }}:${{ ____ }}
            ${{ env.IMAGE }}:latest
```

Copy the long `uses:` lines exactly: the 40-character commit SHAs are the version.
A shortened SHA fails with `Unable to resolve action`.

**The publish job is the same for Python, Node, Go and Java.** Your Dockerfile
carries the language; this job only builds, runs, scans and pushes whatever it
describes. What differs per language is in the table after Step 3.

### What every line does

| Line | What it does | Lecture |
|---|---|---|
| `needs:` | wait for the test job; if the tests fail, this job is skipped (grey) | slide 16 |
| `if: github.event_name == …` | pull requests run the tests but never publish | slide 16 |
| `permissions:` | what this job's token may do. Everything you do not list is **none** | slides 16, 18 |
| `persist-credentials: false` | do not leave the token on disk after the checkout | Week 4 |
| `IMAGE=ghcr.io/${GITHUB_REPOSITORY,,}` | `owner/repo` in lowercase (the two commas), saved for every later step | slide 11 |
| `setup-buildx-action` | starts the BuildKit builder that can use GitHub's cache | slide 16 |
| `load: true` | keep the image on the runner, so the next steps can run and scan it | slide 16 |
| `cache-from` / `cache-to: type=gha` | keep layers in GitHub's Actions cache: the next run prints CACHED | Week 5 |
| smoke test | run the image with a `PORT` you choose, call `/healthz` from outside, up to 15 tries | Week 5 |
| `if: failure()` + `docker logs app` | when something failed, print what your app wrote | Week 5 |
| Trivy `severity`, `ignore-unfixed`, `exit-code` | fail only on CRITICAL problems that already have a fix | slide 23 |
| Trivy `cache-dir` | keeps Trivy's database (about 1.6 GB) outside your repository folder. Without it, the Push step's `COPY . .` copies the database into your image, and the image fails M3's 500 MB limit | slide 22 |
| `login-action` | log in to `ghcr.io` with the job's own token, which expires when the job ends | slides 16, 18 |
| `push: true` + two tags | publish the tested image as `:<commit SHA>` and `:latest` | slide 13 |
| `@<40 characters> # vX.Y.Z` | third-party actions pinned to a commit, version in a comment | Week 4 |

## Step 3 — Commit, open a pull request, merge

```bash
git add .github/workflows/
git commit -m "Publish the image from CI"
git push -u origin publish
```

Open a pull request.

> **Checkpoint.** On the pull request your tests run and **publish is skipped** (grey).
> That is the `if:` line working: pull requests never publish.

Merge the pull request. The merge is a push to `main`, and now `publish` runs.

> **Checkpoint.** Actions → the newest run on `main` → two green boxes joined by a
> line: *Tests* → *Build, scan and publish the image*. Open the *Scan* step and read
> the table. Open the *Push* step: near the end it prints the digest it pushed.

If it is red, read it the Week 4 way: which step, which exact line, what changed.
Common failures below has the usual ones.

### Your language

| Language | Test job (from M2, unchanged) | In the publish job, expect | Compose healthcheck (stretch goal 1) |
|---|---|---|---|
| Python | `actions/setup-python@v7` | the fastest build; `python:3.14-slim` is small | Python's own `urllib` |
| Node | `actions/setup-node@v7` | `npm ci` needs `package-lock.json` committed | Node's own `fetch` |
| Go | `actions/setup-go@v7` | the first build downloads `golang:1.27`; the final image is tiny | none possible: distroless has no shell, so `smoke` retries instead |
| Java | `actions/setup-java@v5` | the slowest first build (JDK and JRE images); the largest image, still under 500 MB | `bash`, which the Temurin image has |

## Step 4 — Make the package public

The marker pulls your image **without logging in**, as a stranger would. So the
package must be public.

1. Your repository page → right sidebar → **Packages** → your package (it has the
   repository's name). No Packages section? The push has not happened yet: go back to
   Step 3.
2. Look at the badge next to the name. If it says **Private**: **Package settings**
   (bottom right) → **Danger Zone** → **Change visibility** → **Public** → type the
   package name → confirm.

**This cannot be undone:** a public package cannot be made private again. That is why
Week 5 kept `.env` and keys out of your image.

> **Checkpoint.** The package page shows **Public**, a tag that is your commit's full
> SHA (`git log -1 --format=%H`), and `latest`.

**Have Docker? Pull it like a stranger would:**

```bash
docker logout ghcr.io
IMAGE=ghcr.io/$(git remote get-url origin | sed -E 's#^.*github\.com[:/]##; s#\.git$##' | tr '[:upper:]' '[:lower:]')
docker pull "$IMAGE:$(git rev-parse HEAD)"
docker run -d --rm --name published -e PORT=9090 -p 9090:9090 "$IMAGE:$(git rev-parse HEAD)"
curl -i localhost:9090/healthz
docker stop published
```

The `IMAGE=` line builds the same lowercase name as the workflow, from your
repository's address. `git rev-parse HEAD` is the commit you are on — pull after
`git pull` on `main`, so it is the commit CI published.

## Step 5 — Mark yourself

```bash
python3 mark_m3.py --repo https://github.com/<you>/<your-project>
```

It clones your repository, reads `ghcr.io` anonymously, reads your run history, and —
if Docker is running — pulls your image and calls `/healthz` on a random port.
No Docker, or on a slow connection? Add `--offline` to check only your files; it tells
you which blocks it could not check.

> **Checkpoint.** `SCORE: 100/100`. Every block lists **every** problem it found,
> so one run tells you everything that is left.

The marker reads your run history through the GitHub API. Without a login it can be
rate-limited: install the GitHub CLI and run `gh auth login`, or set `GH_TOKEN` to a
token. If it cannot read the history it says so and does not take points away.

---

## How M3 is marked

After the deadline the same `mark_m3.py` runs on GitHub's machines, against **the last
commit on your default branch made before Sunday 23:59**. That commit must have its own
green run that published an image.

**Gates — any failure scores 0:** a `Dockerfile` at the repository root · no
credential anywhere in your history, and none in `ENV` or `ARG` · a workflow job that
pushes to `ghcr.io`.

| Block | 25 points when |
|---|---|
| **published** | `ghcr.io/<owner>/<repo>` (lowercase) is **public** · a tag equal to the marked commit's SHA exists (the full SHA, or 7+ characters, with or without `sha-`) · the workflow run for that commit is green · the image has a `linux/amd64` variant |
| **pipeline** | the pushing job has `packages: write` and no `write-all` · it logs in with `GITHUB_TOKEN` · it never publishes from a pull request · it waits for the job that runs `scripts/test.sh` · a scan runs **before** the push and can fail the build · every third-party action is pinned to a full commit SHA, and nothing follows a branch |
| **image hygiene** | the final stage runs as a non-root `USER` · every `FROM` names a real tag, not `latest` · no compiler or build toolchain in the final stage (`golang`, `maven`, `gradle`, a JDK…) · `.dockerignore` excludes `.git` and `.env` · the dependency install comes before `COPY . .` |
| **it runs** | the image tagged with the SHA pulls · it is under 500 MB · `/healthz` answers 200 within 30 seconds on a random `PORT` |

`latest` is not checked: it is a convenience for humans. The image name must be exactly
what the `IMAGE` line produces; an image published under another name cannot be found.

**And one thing the script cannot check:** in Tuesday sessions I open a few
repositories on screen and ask the owner about one line. "Why is `needs:` there? What
happens if I delete `packages: write`?" If you filled the blanks yourself, you know.

Late work: 10 points per started day, down to a floor of 50. Push, then email me the
repository link.

---

## Common failures

**`repository name must be lowercase`** (or `invalid reference format`) in the build step
→ Your GitHub name or repository name has a capital letter, and the image name kept it.
→ Use the `IMAGE=ghcr.io/${GITHUB_REPOSITORY,,}` step exactly; do not type your name into
the workflow.

**Push fails: `denied: permission_denied: write_package`**, or
**`installation not allowed to Create organization package`**
→ The job's token may not write packages. A job with a `permissions:` block gets
**none** for everything it does not list.
→ Add `packages: write` under the **publish** job's `permissions:` (blank 3).

**Push still fails with `permission_denied: write_package`, and `packages: write` is there**
→ The package already existed before your workflow pushed — you pushed it once from
your laptop with a personal token — so it is not linked to your repository.
→ Package page → **Package settings** → **Manage Actions access** → **Add repository**
→ your project → role **Write**. Or delete the package there and let CI create it again.

**The marker says `not publicly pullable`, or `docker pull` says `denied` / `unauthorized`**
→ New packages start private.
→ Step 4. If it is already public, check the name: the marker looks for
`ghcr.io/<owner>/<repo>` in lowercase.

**The marker says `no tag names commit abc1234`**
→ The commit being marked has no image: its run was red, it ran only on a pull request,
or it has not finished yet.
→ Make sure your last commit is on `main` and its run is green. Every push to `main`
publishes a new SHA tag, so the last push needs its own green run.

**`publish` is skipped (grey)**
→ On a pull request: correct, that is the `if:` line. On `main`: your tests failed
first (`needs:`), or blank 2 is not exactly `'push'`.
→ Open the run; the first red job is the one to read.

**`publish` never appears at all**
→ The workflow did not run on `main`: your `on: push: branches:` says `master` and your
branch is `main` (or the opposite), or `publish:` is indented under `test:` instead of
next to it.
→ `publish:` must be at the same indentation as `test:` — two spaces.

**`Unable to resolve action docker/build-push-action@c3c9e26…`** or
**`An action could not be found at the URI`**
→ The SHA was shortened or mistyped.
→ Copy the whole `uses:` line from this page: 40 characters after the `@`.

**`the image is 1700 MB, over the 500 MB limit`** (from `mark_m3.py`), or the Push step
shows **`transferring context: 1.6GB`**
→ Trivy keeps its database in `.cache/` inside your repository folder on the runner, and
the Push step's `COPY . .` copied it into your image.
→ Use the `cache-dir:` line from the job above, or add `.cache` to your `.dockerignore`.
Either works. The lecture's demo used `.dockerignore`.

**`Cache export is not supported for the docker driver`**
→ The `setup-buildx-action` step is missing or comes after the build.
→ It must come before the first `build-push-action` step.

**Smoke test fails: `curl: (7) Failed to connect`, `(52) Empty reply`, or
`(56) Recv failure: Connection reset by peer`** after 15 tries
→ Your app does not listen on `$PORT` inside the container (blank 4 must be `9123`, the
right-hand side of `-p`), listens on `127.0.0.1` instead of `0.0.0.0`, or crashed.
→ The next step, *Show the container's output*, prints what your app wrote. Read it.

**Scan fails: a `CRITICAL` row with a version in *Fixed Version***
→ Your base image contains a package with a known, fixed vulnerability.
→ Re-run the job tomorrow or bump the base image (official images are rebuilt often,
and every CI build pulls the newest one). If the fix is not in any base image yet and
you must continue, add the CVE to a `.trivyignore` file with a reason and an expiry:
`CVE-2026-12345 exp:2026-11-30` — and add `trivyignores: .trivyignore` to the scan
step. Never delete the scan step: the marker checks for it.

**Your *Tests* run shows "cancelled" when *publish* starts, or two workflows cancel
each other**
→ A concurrency group without the workflow name (`group: ${{ github.ref }}`) is shared
by every workflow in the repository.
→ Step 1: `group: ${{ github.workflow }}-${{ github.ref }}`.

**`pip install pyyaml` says `externally-managed-environment`** (Ubuntu, WSL)
→ Ubuntu protects its own Python from `pip`.
→ `sudo apt install python3-yaml`. Or a virtual environment:
`python3 -m venv ~/.venvs/inf345 && ~/.venvs/inf345/bin/pip install pyyaml`, then run
the marker with `~/.venvs/inf345/bin/python mark_m3.py …`.

**`exec format error` when you run the published image on your laptop**
→ You are on an older Intel machine with an `arm64` image, or on a Mac with an image you
pushed by hand. CI builds `amd64`, which Apple M-series Macs also run (Docker emulates).
→ Pull the image CI published, by its SHA tag.

## Stuck?

Try in this order:

1. Open the red run. Find the **first red step**, then the **first line that says
   `ERROR` or `denied`** in it. That line is the cause nine times out of ten.
2. Compare your job with the one on this page, character by character: indentation
   first, then the blanks, then the `uses:` lines.
3. Check Common failures above.
4. Run the marker: it names the block and the exact problem.
5. In the session: paste the error **text** in the chat, not a photo.

After the session, email with `INF 345` and your group in the subject, from your
`@sdu.edu.kz` address. Include **the link to the failing run** and the error line copied
as text. A link gets an answer the same day; "it doesn't work" gets a question back.

---

## Stretch goals (not marked)

### 1. Compose: your app and a smoke test in one file

Create `compose.yaml` in the repository root. For Python:

```yaml
services:
  app:
    build: .
    environment:
      PORT: "8080"
    ports:
      - "8080:8080"
    healthcheck:
      test: ["CMD", "python3", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/healthz')"]
      interval: 2s
      timeout: 2s
      retries: 10

  smoke:
    image: curlimages/curl:8.22.0
    depends_on:
      app:
        condition: service_healthy
    command: ["-fsS", "http://app:8080/healthz"]
```

For **Node**, replace the `test:` line with:

```yaml
      test: ["CMD", "node", "-e", "fetch('http://127.0.0.1:8080/healthz').then(r => process.exit(r.ok ? 0 : 1), () => process.exit(1))"]
```

For **Java** (the Temurin image has `bash`, whose `/dev/tcp` can speak HTTP without curl):

```yaml
      test: ["CMD", "bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/8080 && printf 'GET /healthz HTTP/1.0\\r\\n\\r\\n' >&3 && head -1 <&3 | grep -q ' 200 '"]
```

For **Go** (distroless: no shell, so no healthcheck), delete the `healthcheck:` block and
let `smoke` retry instead:

```yaml
  smoke:
    image: curlimages/curl:8.22.0
    depends_on: [app]
    command: ["--retry", "15", "--retry-delay", "1", "--retry-all-errors", "-fsS", "http://app:8080/healthz"]
```

Run it:

```bash
docker compose up --build --exit-code-from smoke
echo $?                       # 0: smoke reached app by its service name
docker compose down
```

Then break it on purpose, as in Monday's DEMO 1: change `app` to `localhost` in the
smoke command. Predict first, then run. Read which container failed and curl's exit
code. Put it back.

### 2. A release: `v1.0.0` as a tag on the image

Publish a version tag when you push a Git tag. Add a tag trigger to your workflow:

```yaml
on:
  push:
    branches: [main]
    tags: ["v*"]
  pull_request:
```

In the publish job, add this step just before the *Push* step, and give the *Push* step
`tags: ${{ steps.meta.outputs.tags }}` and `labels: ${{ steps.meta.outputs.labels }}`
instead of the two tag lines:

```yaml
      - name: Work out the tags
        id: meta
        uses: docker/metadata-action@dc802804100637a589fabce1cb79ff13a1411302 # v6.2.0
        with:
          images: ${{ env.IMAGE }}
          tags: |
            type=sha,format=long,prefix=
            type=semver,pattern={{version}}
            type=raw,value=latest,enable={{is_default_branch}}
```

Then `git tag v1.0.0 && git push origin v1.0.0`. The image gets `1.0.0` and the SHA
tag; `latest` moves only on `main`. The `labels` add `org.opencontainers.image.source`
and `.revision` to your image: the repository and the commit, readable with
`docker image inspect`.

### 3. Let a bot keep your pins fresh

`.github/dependabot.yml`:

```yaml
version: 2
updates:
  - package-ecosystem: github-actions
    directory: /
    schedule:
      interval: weekly
  - package-ecosystem: docker
    directory: /
    schedule:
      interval: weekly
```

Dependabot now opens pull requests when a pinned action or your `FROM` image has a newer
version. Your pipeline tests each one; you merge.

### 4. Scan on your own laptop

```bash
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock aquasec/trivy:0.74.0 \
  image --severity HIGH,CRITICAL --ignore-unfixed "$IMAGE:$(git rev-parse HEAD)"
```

Then scan an old base for comparison: `python:3.8-slim` has not been rebuilt since
28 September 2024. Never use `aquasec/trivy` versions `0.69.4`, `0.69.5` or `0.69.6`:
those were the malicious ones in March 2026.

### 5. The same job in GitLab CI

Write the publish job as `.gitlab-ci.yml` (Monday's slide 20). Most companies in
Kazakhstan run GitLab; this is the translation you will make in your first job.

## Rollback

To roll back a bad release, revert the commit that bumped the image tag in `k8s/deployment.yaml` and push to `main`:

    git revert <commit-sha>
    git push origin main

Argo CD automatically detects the new commit on `main` and reconciles the cluster back to the previous image tag. We do not use `kubectl rollout undo` because imperative cluster changes drift from Git and are immediately overwritten by Argo CD (`selfHeal: true`).
