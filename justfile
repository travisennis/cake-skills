# List recipes.
default:
    @just --list

# Install this clone's git hooks: commit messages must be Conventional Commits.
hooks:
    git config core.hooksPath .githooks
    @echo "Installed .githooks (commit-msg)."

# Validate every skill: YAML, name/dir, 400 decoded chars, links and anchors.
# Needs Python 3 and PyYAML (Ruby YAML fallback); no Cake required.
validate:
    ./scripts/validate-skills.sh

# Check this repo's catalog in an isolated workspace (needs Cake + Python 3).
catalog:
    @python3 ./scripts/check-catalog.py

# Optional compatibility checks for jq snippets and Cake's CLI/diagnostic surface.
# Needs Python 3; uses jq and Cake when each is on PATH.
compat:
    @python3 ./scripts/check-compat.py

# Copy the skills into ~/.agents/skills (a snapshot; re-run to update).
install:
    mkdir -p "$HOME/.agents/skills"
    cp -R skills/. "$HOME/.agents/skills/"

# Symlink the skills into ~/.agents/skills; fails if a destination is not a symlink.
link:
    @mkdir -p "$HOME/.agents/skills"
    @skipped=0; \
    for d in skills/*/; do \
        name="$(basename "$d")"; \
        dest="$HOME/.agents/skills/$name"; \
        if [ -e "$dest" ] && [ ! -L "$dest" ]; then \
            echo "skip: $dest exists and is not a symlink (run 'just install' to refresh it)" >&2; \
            skipped=$((skipped + 1)); \
            continue; \
        fi; \
        ln -sfn "$PWD/$d" "$dest"; \
    done; \
    if [ "$skipped" -ne 0 ]; then \
        echo "error: link skipped $skipped non-symlink destination(s); use 'just install' to refresh copies or remove them" >&2; \
        exit 1; \
    fi; \
    echo "Linked skills into ~/.agents/skills."
