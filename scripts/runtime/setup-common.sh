#!/bin/bash
# Common utilities for runtime setup scripts

set -euo pipefail

# Colors for output, on a terminal only: piped output stays printable ASCII.
if [[ -t 1 ]]; then
    RED='\033[0;31m'
    GREEN='\033[0;32m'
    YELLOW='\033[1;33m'
    BLUE='\033[0;34m'
    HIGHLIGHT='\033[1;36m'  # Bright cyan for highlighting
    RESET='\033[0m'         # Reset all formatting
    NC='\033[0m' # No Color
else
    RED='' GREEN='' YELLOW='' BLUE='' HIGHLIGHT='' RESET='' NC=''
fi

# Logging functions
log_info() {
    echo -e "${BLUE}[i] $1${NC}"
}

log_success() {
    echo -e "${GREEN}[+] $1${NC}"
}

log_warning() {
    echo -e "${YELLOW}[!] $1${NC}"
}

log_error() {
    echo -e "${RED}[x] $1${NC}"
}

# Setup reports success only when the installed runtime runs (#6582): one
# --version probe; a failure exits non-zero with the caller's remedy. With an
# expected version, the probe must also report exactly that version as a word.
require_runnable() {
    local binary="$1" name="$2" remedy="$3" expected="${4:-}"
    local version word
    if version=$("$binary" --version 2>&1); then
        if [[ -n "$expected" ]]; then
            local found=false
            # Every line of the output counts: a startup notice may precede the version.
            read -r -d '' -a words <<< "$version" || true
            for word in "${words[@]}"; do
                word="${word%.}"
                [[ "${word#v}" == "$expected" ]] && found=true
            done
            if [[ "$found" != true ]]; then
                log_error "$name runs but reports '$version', not the requested version $expected"
                log_info "$remedy"
                exit 1
            fi
        fi
        log_success "$name installed successfully! Version: $version"
        return 0
    fi
    log_error "$name was installed but its version check failed: ${version:-no output}"
    log_info "$remedy"
    log_info "Troubleshooting: https://microsoft.github.io/apm/reference/cli/runtime/"
    exit 1
}

# Platform detection matching build-release.yml
detect_platform() {
    local os=$(uname -s | tr '[:upper:]' '[:lower:]')
    local arch=$(uname -m)
    
    case "$os" in
        linux*)
            case "$arch" in
                x86_64|amd64)
                    DETECTED_PLATFORM="linux-x86_64"
                    ;;
                aarch64|arm64)
                    DETECTED_PLATFORM="linux-aarch64"
                    ;;
                *)
                    log_error "Unsupported Linux architecture: $arch"
                    exit 1
                    ;;
            esac
            ;;
        darwin*)
            case "$arch" in
                x86_64)
                    DETECTED_PLATFORM="darwin-x86_64"
                    ;;
                arm64)
                    DETECTED_PLATFORM="darwin-arm64"
                    ;;
                *)
                    log_error "Unsupported macOS architecture: $arch"
                    exit 1
                    ;;
            esac
            ;;
        *)
            log_error "Unsupported operating system: $os"
            exit 1
            ;;
    esac
    
    log_info "Detected platform: $DETECTED_PLATFORM"
}

# Create APM runtime directory
ensure_apm_runtime_dir() {
    local runtime_dir="$HOME/.apm/runtimes"
    if [[ ! -d "$runtime_dir" ]]; then
        log_info "Creating APM runtime directory: $runtime_dir"
        mkdir -p "$runtime_dir"
    fi
}

# Add APM runtimes to PATH if not already present
ensure_path_updated() {
    local runtime_dir="$HOME/.apm/runtimes"
    local shell_rc=""
    
    # First, update the current session PATH immediately
    if [[ ":$PATH:" != *":$runtime_dir:"* ]]; then
        export PATH="$runtime_dir:$PATH"
        log_info "Added $runtime_dir to current session PATH"
    fi
    
    # Detect shell and appropriate RC file for persistent PATH updates
    case "$SHELL" in
        */zsh)
            shell_rc="$HOME/.zshrc"
            ;;
        */bash)
            shell_rc="$HOME/.bashrc"
            if [[ ! -f "$shell_rc" && -f "$HOME/.bash_profile" ]]; then
                shell_rc="$HOME/.bash_profile"
            fi
            ;;
        *)
            log_warning "Unknown shell: $SHELL. You may need to manually add $runtime_dir to your PATH"
            log_success "Runtime binaries are available in current session"
            return
            ;;
    esac
    
    # Check if shell RC already contains the runtime directory
    if [[ -f "$shell_rc" ]] && grep -q "\.apm/runtimes" "$shell_rc"; then
        log_info "PATH already configured in $shell_rc"
    else
        log_info "Adding $runtime_dir to PATH in $shell_rc"
        echo "" >> "$shell_rc"
        echo "# Added by APM runtime setup" >> "$shell_rc"
        echo "export PATH=\"\$HOME/.apm/runtimes:\$PATH\"" >> "$shell_rc"
        log_info "PATH updated in $shell_rc for future sessions"
    fi
    
    log_success "Runtime binaries are now available!"
}

# Download file with progress
download_file() {
    local url="$1"
    local output="$2"
    local description="${3:-file}"
    
    log_info "Downloading $description from $url"
    
    if command -v curl >/dev/null 2>&1; then
        # Use curl's transient-error policy, never retry every error or a bad digest.
        # The retry window limits new attempts; max-time also bounds each transfer.
        if curl --fail -L --progress-bar \
            --retry 3 --retry-delay 1 --retry-max-time 30 \
            --connect-timeout 10 --max-time 120 "$url" -o "$output"; then
            return 0
        fi
    elif command -v wget >/dev/null 2>&1; then
        if wget --progress=bar "$url" -O "$output"; then
            return 0
        fi
    else
        log_error "Neither curl nor wget is available. Please install one of them."
        exit 1
    fi

    rm -f -- "$output"
    log_error "Failed to download $description. Check your connection and retry."
    # Exit explicitly while the caller's temporary-directory trap is still in scope.
    exit 1
}

# Verify file was downloaded and is executable
verify_binary() {
    local binary_path="$1"
    local binary_name="$2"
    
    if [[ ! -f "$binary_path" ]]; then
        log_error "$binary_name binary not found at $binary_path"
        exit 1
    fi
    
    chmod +x "$binary_path"
    
    if [[ ! -x "$binary_path" ]]; then
        log_error "$binary_name binary is not executable"
        exit 1
    fi
    
    log_success "$binary_name binary installed and verified"
}
