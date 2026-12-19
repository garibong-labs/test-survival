# Installation and setup

Install the CLI, build the runner image, store model credentials, and connect the KTester author tool. The [README](../README.md) has the short version.

## Install

Install the CLI from this repository with uv. Replace `/path/to/test-survival` with your checkout.

```sh
uv python install 3.12
uv tool install --editable /path/to/test-survival
uv tool update-shell
```

Open a new shell after updating its path. The `survival` command then works from any directory without activating a virtual environment.

For local development, use a `.venv` instead:

```sh
cd /path/to/test-survival
uv venv --python 3.12 .venv
uv pip install -e '.[dev]'
source .venv/bin/activate
```

The development install includes pytest:

```sh
pytest -q
```

The CLI requires Python 3.12 or newer and PyYAML. Docker supplies the Java tools.

Java/Maven projects support JUnit 4 and JUnit 5. JavaScript project and generator combinations are recognized but are not implemented in this version.

## Runner image and Maven cache

Build a runner image for each JDK version your target projects need. For JDK 25, run this from the test-survival checkout:

```sh
cd /path/to/test-survival
docker build --build-arg JDK_VERSION=25 -t survival-java:25 docker/java
```

Build the image once and reuse it across experiments. Change the build argument and tag when you need another JDK version.

Image mode mounts the named Docker volume `survival-m2` at `/root/.m2` by default. Maven downloads survive container removal. Set `runner.docker.m2_volume` to use a different named volume; Compose keeps its own volume configuration.

Runner setup resolves the anchor project's dependencies after the runner jars. New POM digests also run `dependency:go-offline`, first offline and then online if needed, with retries for HTTP 429 and transfer failures. Classpath entries are checked inside the container before compilation, test execution, coverage, and import repair. Missing entries trigger `dependency:build-classpath`; only a validated replacement is published to `work/classpaths/`.

During prepare, up to `runner.workers.build` builds can resolve distinct classpath
cache files concurrently. Offline dependency goals can overlap. Online dependency
retries run one at a time per shared Maven local repository.

An explicit bind mount at `/root/.m2` or a parent directory takes precedence over the named volume.

All Java builds, inventories, test launches, and JaCoCo runs execute inside Docker. The CLI and native model client run on the host.

## Model credentials

Store your API key in an env file outside the repositories, such as `/absolute/path/to/private/model.env`. Never commit this file.

```dotenv
OPENROUTER_API_KEY=replace-with-your-key
```

Point each experiment at that file:

```yaml
model:
  provider: openrouter
  name: openai/gpt-oss-120b
  env_file: /absolute/path/to/private/model.env
  env_key: OPENROUTER_API_KEY
```

Credentials are read privately and excluded from model-call records. An environment variable with the configured key name takes precedence over the file.

Omit `model.env_file` to read credentials only from the process environment. Host paths beginning with `~` expand to your home directory when loaded; result-affecting paths retain their written spelling in configuration hashes.

## KTester

KTester also needs the existing KTester author tool and its container dependencies. Create a Compose override for each target project, alongside that fork's experiment configuration or Docker files.

For example, `docker/compose.survival.yml` in the target fork can map the project and author-tool checkouts:

```yaml
services:
  ktester:
    volumes:
      - /absolute/path/to/target-fork:/repo
      - /absolute/path/to/KTester:/work
```

Use the KTester base Compose file followed by this override in the generator's configuration:

```yaml
generators:
  - name: ktester
    method: ktester
    impl: author-tool
    tool_path: /absolute/path/to/KTester
    tool_repo: https://github.com/your-account/KTester
    tool_commit: 1a2b3c4d
    docker:
      compose_files:
        - /absolute/path/to/KTester/docker/compose.yml
        - /absolute/path/to/target-fork/docker/compose.survival.yml
      service: ktester
      mounts:
        /absolute/path/to/target-fork: /repo
        /absolute/path/to/KTester: /work
```

`tool_repo` and `tool_commit` name the repository and commit the checkout must be; the run stops before using the tool otherwise ([Author-tool source](experiment-configuration.md#author-tool-source)).

A generator's `docker` block replaces `runner.docker` for that generator. This lets KTester use its JDK 17 environment while the main runner uses a newer JDK.

Keep the host-to-container paths in `mounts` consistent with the Compose volumes. The CLI uses these mappings to translate paths in commands.
