# The Gemba Board in one image: the board, its scheduled jobs and the programs that the session script needs.
# The agent tools (Claude Code, Codex and others) are not in the image. Run the agents on a node (Settings, Nodes),
# or make your own image from this one and install the tools there.

# Stage 1: build the React pages.
FROM node:24-bookworm-slim AS pages
WORKDIR /src/main-gemba/ui
COPY main-gemba/ui/package.json main-gemba/ui/package-lock.json ./
RUN npm ci --ignore-scripts
COPY main-gemba/ui ./
RUN npm run build

# Stage 2: the board.
FROM python:3.12-slim-bookworm
# git, tmux and gh: the session script. openssh-client: the nodes. gnupg and openssl: the optional vault.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git tmux gh openssh-client gnupg openssl \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 gemba \
 && install -d -o gemba -g gemba -m 700 /data
WORKDIR /src
COPY constraints.txt ./
COPY main-gemba ./main-gemba
COPY --from=pages /src/main-gemba/ui/dist ./main-gemba/ui/dist
RUN pip install --no-cache-dir -c constraints.txt ./main-gemba
USER gemba
ENV GEMBA_DATA=/data
VOLUME /data
EXPOSE 8080
# 0.0.0.0 is inside the container. docker-compose.yml opens the port only to this computer.
CMD ["gemba", "serve", "--host", "0.0.0.0"]
