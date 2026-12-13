#!/usr/bin/env bash
set -euo pipefail

# AI Hedge Fund - One-shot machine setup script (macOS & Linux)
# Installs missing runtimes (Python 3.11+, uv, Poetry, Node.js LTS/npm),
# provisions .venv and frontend node_modules, and initializes .env.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

BLUE='\033[0;34m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

info()    { echo -e "${BLUE}[INFO]${NC} $*"; }
success() { echo -e "${GREEN}[OK]${NC} $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC} $*"; }
error()   { echo -e "${RED}[ERROR]${NC} $*" >&2; }

command_exists() {
  command -v "$1" >/dev/null 2>&1
}

refresh_path() {
  export PATH="$HOME/.local/bin:$HOME/.local/node/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
}

append_shell_profile_block() {
  local marker="# >>> ai-hedge-fund setup >>>"
  local profiles=()

  if [ "$(uname -s)" = "Darwin" ] || [ -f "$HOME/.zshrc" ]; then
    profiles+=("$HOME/.zshrc")
  fi
  if [ -f "$HOME/.bashrc" ]; then
    profiles+=("$HOME/.bashrc")
  fi
  if [ ${#profiles[@]} -eq 0 ]; then
    profiles+=("$HOME/.profile")
  fi

  for profile in "${profiles[@]}"; do
    touch "$profile"
    if ! grep -qF "$marker" "$profile" 2>/dev/null; then
      cat >> "$profile" <<'EOF'

# >>> ai-hedge-fund setup >>>
export PATH="$HOME/.local/bin:$PATH"
# <<< ai-hedge-fund setup <<<
EOF
      info "Added ~/.local/bin to PATH in $profile"
    fi
  done
}

install_uv_and_python() {
  refresh_path

  if ! command_exists uv; then
    info "Installing uv (Python toolchain manager)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    refresh_path
  fi
  success "uv available: $(uv --version)"

  local py_bin=""
  if py_bin="$(uv python find 3.11 2>/dev/null)" && [ -x "$py_bin" ]; then
    success "Python 3.11 found: $("$py_bin" --version)"
  else
    info "Installing Python 3.11 via uv..."
    uv python install 3.11
    py_bin="$(uv python find 3.11)"
    success "Python 3.11 installed: $("$py_bin" --version)"
  fi

  PYTHON311_BIN="$py_bin"
}

install_poetry() {
  refresh_path

  if ! command_exists poetry; then
    info "Installing Poetry via uv..."
    uv tool install poetry --python "$PYTHON311_BIN"
    refresh_path
  fi
  success "Poetry available: $(poetry --version)"
}

install_backend_deps() {
  info "Setting up backend Python virtual environment (.venv)..."
  export POETRY_VIRTUALENVS_IN_PROJECT=true
  poetry config virtualenvs.in-project true

  if [ ! -x "$ROOT_DIR/.venv/bin/python" ]; then
    poetry env use "$PYTHON311_BIN"
  fi

  info "Installing Python dependencies with Poetry..."
  if ! poetry check --lock >/dev/null 2>&1; then
    warn "poetry.lock is out of sync with pyproject.toml; running poetry lock..."
    poetry lock --no-interaction
  fi
  poetry install --no-interaction

  if "$ROOT_DIR/.venv/bin/python" -c "import fastapi, uvicorn" >/dev/null 2>&1; then
    success "Backend dependencies verified in $ROOT_DIR/.venv"
  else
    error "Backend dependency verification failed."
    exit 1
  fi
}

install_node() {
  refresh_path

  local need_node=false
  if ! command_exists node || ! command_exists npm; then
    need_node=true
  else
    local node_major
    node_major="$(node -v | sed -E 's/^v([0-9]+).*/\1/')"
    if [ "${node_major:-0}" -lt 18 ]; then
      warn "Node.js $(node -v) is older than v18; installing Node.js LTS..."
      need_node=true
    fi
  fi

  if [ "$need_node" = true ]; then
    local os_raw arch_raw node_os node_arch node_version archive_url tmp_dir
    os_raw="$(uname -s)"
    arch_raw="$(uname -m)"

    case "$os_raw" in
      Darwin) node_os="darwin" ;;
      Linux)  node_os="linux" ;;
      *)
        error "Unsupported OS for automatic Node.js install: $os_raw"
        exit 1
        ;;
    esac

    case "$arch_raw" in
      arm64|aarch64) node_arch="arm64" ;;
      x86_64|amd64)  node_arch="x64" ;;
      *)
        error "Unsupported architecture for automatic Node.js install: $arch_raw"
        exit 1
        ;;
    esac

    info "Resolving latest Node.js LTS release..."
    node_version="$("$PYTHON311_BIN" -c '
import json, urllib.request
with urllib.request.urlopen("https://nodejs.org/dist/index.json", timeout=30) as resp:
    releases = json.load(resp)
for entry in releases:
    if entry.get("lts"):
        print(entry["version"])
        break
')"
    if [ -z "$node_version" ]; then
      error "Could not determine latest Node.js LTS version."
      exit 1
    fi

    archive_url="https://nodejs.org/dist/${node_version}/node-${node_version}-${node_os}-${node_arch}.tar.gz"
    tmp_dir="$(mktemp -d)"
    info "Downloading Node.js ${node_version} (${node_os}-${node_arch})..."
    curl -fsSL "$archive_url" -o "$tmp_dir/node.tar.gz"

    rm -rf "$HOME/.local/node"
    mkdir -p "$HOME/.local/node" "$HOME/.local/bin"
    tar -xzf "$tmp_dir/node.tar.gz" -C "$HOME/.local/node" --strip-components=1
    rm -rf "$tmp_dir"

    for bin_name in node npm npx; do
      if [ -x "$HOME/.local/node/bin/$bin_name" ]; then
        ln -sf "$HOME/.local/node/bin/$bin_name" "$HOME/.local/bin/$bin_name"
      fi
    done
    refresh_path
  fi

  success "Node.js $(node -v) and npm $(npm -v) ready"
}

install_frontend_deps() {
  info "Installing frontend dependencies in app/frontend..."
  (
    cd "$ROOT_DIR/app/frontend"
    npm install
  )
  success "Frontend dependencies installed"
}

setup_env_file() {
  if [ ! -f "$ROOT_DIR/.env" ]; then
    if [ -f "$ROOT_DIR/.env.example" ]; then
      cp "$ROOT_DIR/.env.example" "$ROOT_DIR/.env"
      warn "Created .env from .env.example. Add your LLM/API keys in .env before running agents."
    else
      warn "No .env or .env.example found; skipping .env creation."
    fi
  else
    success ".env already exists"
  fi
}

main() {
  info "Starting AI Hedge Fund machine setup..."

  if ! command_exists curl; then
    error "curl is required to run setup.sh"
    exit 1
  fi

  install_uv_and_python
  install_poetry
  install_backend_deps
  install_node
  install_frontend_deps
  setup_env_file
  append_shell_profile_block

  echo ""
  success "Setup complete!"
  echo "To run the services:"
  echo "  Backend  (port 8008): ./restart_backend.sh"
  echo "  Frontend (port 5178): ./restart_frontend.sh"
  echo ""

  if [ "${1:-}" = "--start" ]; then
    info "Starting backend and frontend..."
    "$ROOT_DIR/restart_backend.sh"
    "$ROOT_DIR/restart_frontend.sh"
  fi
}

main "$@"
