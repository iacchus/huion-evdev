#!/usr/bin/env bash
set -euo pipefail
shopt -s nullglob

if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "Erro: execute este script dentro da raiz do repositório huion-evdev."
  exit 1
fi

BRANCH="chore/organize-repo"
if git show-ref --verify --quiet "refs/heads/$BRANCH"; then
  git checkout "$BRANCH"
else
  git checkout -b "$BRANCH"
fi

mkdir -p legacy local

# 1. Promover as versões ativas para pastas fixas
promote_dir() {
  local src="$1"
  local dst="$2"
  if [ -d "$src" ]; then
    if [ -e "$dst" ]; then
      echo "Aviso: '$dst' já existe — mantendo e pulando '$src'."
    else
      mv "$src" "$dst"
      echo "Promovido: $src -> $dst"
    fi
  fi
}

promote_dir "kamvas_daemon-018" "kamvas_daemon"
promote_dir "kamvas_stroke-011" "kamvas_stroke"
promote_dir "kamvas_gui-014"    "kamvas_gui"

# 2. Mover versões antigas e scripts legados da raiz para legacy/
for dir in kamvas_daemon-* kamvas_stroke-* kamvas_gui-*; do
  [ -e "$dir" ] || continue
  mv "$dir" "legacy/"
  echo "Arquivado em legacy/: $dir"
done

LEGACY_FILES=(
  find-event-path.py
  huion-libinput-record.yml
  inspect_pen.py
  inspect_pen_logs.txt
  kamvas_async_pen_deck.py
  kamvas_pen_deck.py
  otd_script_binder.py
  otd_script_binder_uinput.py
  otd_script_binder_uinput-*.py
)

for f in "${LEGACY_FILES[@]}"; do
  [ -e "$f" ] || continue
  mv "$f" "legacy/"
  echo "Arquivado em legacy/: $f"
done

# 3. Garantir entradas essenciais no .gitignore
touch .gitignore
for pattern in "__pycache__/" "*.py[cod]" ".venv/" "local/" "*.zip"; do
  if ! grep -qxF "$pattern" .gitignore; then
    echo "$pattern" >> .gitignore
  fi
done

echo ""
echo "Organização concluída no branch '$BRANCH'."
echo "Confira com 'git status' e, quando estiver satisfeito, faça o commit."
