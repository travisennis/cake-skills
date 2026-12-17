# List recipes.
default:
    @just --list

# Install this clone's git hooks: commit messages must be Conventional Commits.
hooks:
    git config core.hooksPath .githooks
    @echo "Installed .githooks (commit-msg)."

# Validate every skill: frontmatter, name/dir match, 400-char budget, links.
validate:
    ./scripts/validate-skills.sh

# Report cake's rendered skill-catalog size and description warnings (needs `cake`).
catalog:
    @tmp="$(mktemp -d)"; \
    mkdir -p "$tmp/.agents/skills"; \
    for d in skills/*/; do ln -sfn "$PWD/$d" "$tmp/.agents/skills/$(basename "$d")"; done; \
    (cd "$tmp" && cake debug skills); \
    rm -rf "$tmp"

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
