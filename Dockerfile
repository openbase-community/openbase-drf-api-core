FROM public.ecr.aws/docker/library/python:3.14-slim AS python-base

# Splits the app requirements file into one file per install slot. Each slot
# below reads only its own file, and BuildKit keys a file taken from another
# stage on its content, so a slot is rebuilt only when its own requirement (or
# an earlier slot) changes.
FROM python-base AS app-requirement-slots

# The deploy engine (openbase_deploy.build) rewrites this exact line to read
# the requirements file it generates outside the build context, so the file
# never reaches `COPY . /app` below. Keep the line as it is.
COPY private_github_repos.txt /tmp/private_github_repos.txt

RUN mkdir /slots && \
    for slot in 1 2 3 4 5 6 7 8 9; do \
        sed -n "${slot}p" /tmp/private_github_repos.txt > "/slots/${slot}.txt"; \
    done && \
    tail -n +10 /tmp/private_github_repos.txt > /slots/rest.txt

FROM python-base

COPY --from=ghcr.io/astral-sh/uv:0.9.4 /uv /uvx /bin/

EXPOSE 8000

# Keeps Python from generating .pyc files in the container
ENV PYTHONDONTWRITEBYTECODE=1

# Turns off buffering for easier container logging
ENV PYTHONUNBUFFERED=1
ENV UV_PROJECT_ENVIRONMENT=/app/.venv
ENV UV_LINK_MODE=copy
ENV PATH="/app/.venv/bin:${PATH}"

# Install requirements
RUN apt-get update && apt-get install -y bash ffmpeg curl postgresql-client git awscli

# Keeps uv's download cache out of the image layers. Set after the apt layer
# so that layer keeps its cache key.
ENV UV_NO_CACHE=1

# Creates the non-root runtime user with an explicit UID before the app is
# copied in. Everything under /app is then written by that user, so no
# recursive chown is needed afterwards: one used to copy all of /app, the
# virtualenv included, into one more layer.
# For more info, please refer to https://aka.ms/vscode-docker-python-configure-containers
RUN adduser -u 5678 --disabled-password --gecos "" appuser && \
    mkdir /app && chown appuser:appuser /app

WORKDIR /app
COPY --chown=appuser:appuser . /app

# The installs below run as the runtime user. Build secrets are mounted with
# its UID so it can read them; they stay in secret mounts and never reach a
# layer.
USER appuser

RUN --mount=type=secret,id=gh_pat,uid=5678 \
    --mount=type=secret,id=openbase_platform_github_token,uid=5678 \
    --mount=type=secret,id=openbase_github_tokens_json,uid=5678 \
    python /app/scripts/configure_github_auth.py configure && \
    uv sync --frozen --no-dev --no-editable && \
    uv pip install --python /app/.venv/bin/python . && \
    python /app/scripts/configure_github_auth.py cleanup

# App requirements are installed one-per-RUN on purpose: each of the first
# slots gets its own Docker layer and mounts only its own requirement file, so
# bumping one requirement rebuilds that slot and the ones after it, not the
# slots before it. Requirements beyond the explicit slots are installed in the
# final catch-all layer so they are never silently skipped.
RUN --mount=type=secret,id=gh_pat,uid=5678 \
    --mount=type=secret,id=openbase_platform_github_token,uid=5678 \
    --mount=type=secret,id=openbase_github_tokens_json,uid=5678 \
    --mount=type=bind,from=app-requirement-slots,source=/slots/1.txt,target=/tmp/app-requirement.txt \
    if [ -s /tmp/app-requirement.txt ]; then \
        python /app/scripts/configure_github_auth.py configure && \
        xargs -r uv pip install --python /app/.venv/bin/python < /tmp/app-requirement.txt && \
        python /app/scripts/configure_github_auth.py cleanup; \
    fi

RUN --mount=type=secret,id=gh_pat,uid=5678 \
    --mount=type=secret,id=openbase_platform_github_token,uid=5678 \
    --mount=type=secret,id=openbase_github_tokens_json,uid=5678 \
    --mount=type=bind,from=app-requirement-slots,source=/slots/2.txt,target=/tmp/app-requirement.txt \
    if [ -s /tmp/app-requirement.txt ]; then \
        python /app/scripts/configure_github_auth.py configure && \
        xargs -r uv pip install --python /app/.venv/bin/python < /tmp/app-requirement.txt && \
        python /app/scripts/configure_github_auth.py cleanup; \
    fi

RUN --mount=type=secret,id=gh_pat,uid=5678 \
    --mount=type=secret,id=openbase_platform_github_token,uid=5678 \
    --mount=type=secret,id=openbase_github_tokens_json,uid=5678 \
    --mount=type=bind,from=app-requirement-slots,source=/slots/3.txt,target=/tmp/app-requirement.txt \
    if [ -s /tmp/app-requirement.txt ]; then \
        python /app/scripts/configure_github_auth.py configure && \
        xargs -r uv pip install --python /app/.venv/bin/python < /tmp/app-requirement.txt && \
        python /app/scripts/configure_github_auth.py cleanup; \
    fi

RUN --mount=type=secret,id=gh_pat,uid=5678 \
    --mount=type=secret,id=openbase_platform_github_token,uid=5678 \
    --mount=type=secret,id=openbase_github_tokens_json,uid=5678 \
    --mount=type=bind,from=app-requirement-slots,source=/slots/4.txt,target=/tmp/app-requirement.txt \
    if [ -s /tmp/app-requirement.txt ]; then \
        python /app/scripts/configure_github_auth.py configure && \
        xargs -r uv pip install --python /app/.venv/bin/python < /tmp/app-requirement.txt && \
        python /app/scripts/configure_github_auth.py cleanup; \
    fi

RUN --mount=type=secret,id=gh_pat,uid=5678 \
    --mount=type=secret,id=openbase_platform_github_token,uid=5678 \
    --mount=type=secret,id=openbase_github_tokens_json,uid=5678 \
    --mount=type=bind,from=app-requirement-slots,source=/slots/5.txt,target=/tmp/app-requirement.txt \
    if [ -s /tmp/app-requirement.txt ]; then \
        python /app/scripts/configure_github_auth.py configure && \
        xargs -r uv pip install --python /app/.venv/bin/python < /tmp/app-requirement.txt && \
        python /app/scripts/configure_github_auth.py cleanup; \
    fi

RUN --mount=type=secret,id=gh_pat,uid=5678 \
    --mount=type=secret,id=openbase_platform_github_token,uid=5678 \
    --mount=type=secret,id=openbase_github_tokens_json,uid=5678 \
    --mount=type=bind,from=app-requirement-slots,source=/slots/6.txt,target=/tmp/app-requirement.txt \
    if [ -s /tmp/app-requirement.txt ]; then \
        python /app/scripts/configure_github_auth.py configure && \
        xargs -r uv pip install --python /app/.venv/bin/python < /tmp/app-requirement.txt && \
        python /app/scripts/configure_github_auth.py cleanup; \
    fi

RUN --mount=type=secret,id=gh_pat,uid=5678 \
    --mount=type=secret,id=openbase_platform_github_token,uid=5678 \
    --mount=type=secret,id=openbase_github_tokens_json,uid=5678 \
    --mount=type=bind,from=app-requirement-slots,source=/slots/7.txt,target=/tmp/app-requirement.txt \
    if [ -s /tmp/app-requirement.txt ]; then \
        python /app/scripts/configure_github_auth.py configure && \
        xargs -r uv pip install --python /app/.venv/bin/python < /tmp/app-requirement.txt && \
        python /app/scripts/configure_github_auth.py cleanup; \
    fi

RUN --mount=type=secret,id=gh_pat,uid=5678 \
    --mount=type=secret,id=openbase_platform_github_token,uid=5678 \
    --mount=type=secret,id=openbase_github_tokens_json,uid=5678 \
    --mount=type=bind,from=app-requirement-slots,source=/slots/8.txt,target=/tmp/app-requirement.txt \
    if [ -s /tmp/app-requirement.txt ]; then \
        python /app/scripts/configure_github_auth.py configure && \
        xargs -r uv pip install --python /app/.venv/bin/python < /tmp/app-requirement.txt && \
        python /app/scripts/configure_github_auth.py cleanup; \
    fi

RUN --mount=type=secret,id=gh_pat,uid=5678 \
    --mount=type=secret,id=openbase_platform_github_token,uid=5678 \
    --mount=type=secret,id=openbase_github_tokens_json,uid=5678 \
    --mount=type=bind,from=app-requirement-slots,source=/slots/9.txt,target=/tmp/app-requirement.txt \
    if [ -s /tmp/app-requirement.txt ]; then \
        python /app/scripts/configure_github_auth.py configure && \
        xargs -r uv pip install --python /app/.venv/bin/python < /tmp/app-requirement.txt && \
        python /app/scripts/configure_github_auth.py cleanup; \
    fi

RUN --mount=type=secret,id=gh_pat,uid=5678 \
    --mount=type=secret,id=openbase_platform_github_token,uid=5678 \
    --mount=type=secret,id=openbase_github_tokens_json,uid=5678 \
    --mount=type=bind,from=app-requirement-slots,source=/slots/rest.txt,target=/tmp/app-requirements.txt \
    if [ -s /tmp/app-requirements.txt ]; then \
        python /app/scripts/configure_github_auth.py configure && \
        while IFS= read -r requirement; do \
            if [ -n "${requirement}" ]; then \
                uv pip install --python /app/.venv/bin/python "${requirement}" || exit 1; \
            fi; \
        done < /tmp/app-requirements.txt && \
        python /app/scripts/configure_github_auth.py cleanup; \
    fi

# The full, token-free requirements list, kept in the image for reference.
# Copied last so it never invalidates an install layer.
COPY --from=app-requirement-slots /tmp/private_github_repos.txt /tmp/private_github_repos.txt
