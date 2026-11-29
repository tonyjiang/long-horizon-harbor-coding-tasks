FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y \
    ca-certificates \
    curl \
    git \
    procps \
    python3 \
    python3-pip \
    python3-venv \
    sqlite3 \
    && rm -rf /var/lib/apt/lists/*

# The app's dependencies and the test tools. The agent and the verifier both
# run with no package index, so everything they need is installed here.
RUN pip3 install --break-system-packages \
    Flask==3.1.3 \
    click==8.5.1 \
    PyYAML==6.0.4 \
    pytest==8.4.1 \
    pytest-json-ctrf==0.3.5

# The agent can reach only the model API, so Claude Code must be in the image.
RUN curl -fsSL https://downloads.claude.ai/claude-code-releases/bootstrap.sh | bash -s -- 2.1.329

COPY app /app
WORKDIR /app

# Editable install, so the `plentiful` command runs whatever is in /app.
RUN pip3 install --break-system-packages --no-deps --no-build-isolation -e .

# A synthetic app-data snapshot dated 2026-03-01, with the app's clock pinned to that
# day, and a pristine archive of the same. It holds the database, the AWS
# state and bills, and the records ops kept outside the database: invoices as
# sent, bank statements, credit notes.
COPY app-data-snapshot /app/var
RUN mkdir -p /opt/plentiful && tar -czf /opt/plentiful/app-data-snapshot.tar.gz -C /app var

# A git baseline, so the agent can diff its own work.
RUN git init -q && git add -A && \
    git -c user.name=plentiful -c user.email=dev@plentiful.ai commit -qm "Plentiful control plane 0.9.4"
