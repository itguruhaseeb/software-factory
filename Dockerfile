# The factory in a container: Python, git, Node.js and the Claude Code CLI.
#
#   docker build -t software-factory .
#   docker run --rm software-factory demo --clean                      # no key needed
#   docker run --rm -it -u "$(id -u):$(id -g)" -e HOME=/tmp -e ANTHROPIC_API_KEY \
#     -v "$PWD":/work software-factory run --request "what to build"
#
# A container is the start of a wall, not the whole wall. See sandbox/README.md
# for the network allow list and the read-only mounts, and test them with sandbox/wall_check.py.
FROM node:22-slim AS node

FROM python:3.12-slim
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory '*' \
 && npm install --global @anthropic-ai/claude-code \
 && npm cache clean --force

WORKDIR /opt/software-factory
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY factory ./factory
RUN pip install --no-cache-dir ".[postgres]" && useradd --create-home --uid 1000 factory

USER factory
WORKDIR /work
ENTRYPOINT ["factory"]
CMD ["--help"]
