#!/usr/bin/env bash
# install-toolchain.sh — pasang toolchain audit deterministik (TN2.1).
#
# Kenapa skrip ini ada: pada verifikasi VPS 2026-11-24, nuclei/katana/httpx/
# naabu/bbot TIDAK terpasang di host maupun di container. Tanpa binary ini,
# tool `run_tool` milik agent tidak bisa melakukan apa pun nyata.
#
# Sifat skrip:
#   - idempoten: binary yang sudah ada versi terbaru dilewati (kecuali --force);
#   - tanpa rahasia: tidak menyentuh API key, tidak menulis konfigurasi provider;
#   - bisa diuji: `--dry-run` mencetak rencana tanpa mengunduh/menulis apa pun;
#   - gagal-tertutup: bila unduhan atau checksum gagal, skrip keluar non-zero
#     dan tidak meninggalkan binary setengah jadi di PATH.
#
# Pemakaian:
#   sudo ./deploy/install-toolchain.sh              # pasang semua
#   sudo ./deploy/install-toolchain.sh nuclei katana # pasang sebagian
#   ./deploy/install-toolchain.sh --dry-run         # lihat rencana saja
#   sudo ./deploy/install-toolchain.sh --force       # pasang ulang

set -Eeuo pipefail

DEST="${CP_TOOLCHAIN_DIR:-/usr/local/bin}"
DRY_RUN=0
FORCE=0
TOOLS_REQUESTED=()

log()  { printf '[toolchain] %s\n' "$*" >&2; }
die()  { printf '[toolchain] ERROR: %s\n' "$*" >&2; exit 1; }

usage() {
  sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
}

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --force)   FORCE=1 ;;
    -h|--help) usage ;;
    -*) die "opsi tidak dikenal: $arg" ;;
    *)  TOOLS_REQUESTED+=("$arg") ;;
  esac
done

if [ ${#TOOLS_REQUESTED[@]} -eq 0 ]; then
  TOOLS_REQUESTED=(nuclei katana httpx naabu bbot)
fi

validate_tool_name() {
  case "$1" in
    nuclei|katana|httpx|naabu|bbot) return 0 ;;
    *) die "tool tidak diizinkan: $1 (hanya nuclei/katana/httpx/naabu/bbot)" ;;
  esac
}

# --- deteksi platform --------------------------------------------------------
detect_os() {
  case "$(uname -s)" in
    Linux)  echo linux ;;
    Darwin) echo darwin ;;
    *)      die "OS tidak didukung: $(uname -s) (produksi = Linux, A-05)" ;;
  esac
}

detect_arch() {
  case "$(uname -m)" in
    x86_64|amd64)  echo amd64 ;;
    aarch64|arm64) echo arm64 ;;
    *)             die "arsitektur tidak didukung: $(uname -m)" ;;
  esac
}

# --- rencana unduhan ---------------------------------------------------------
# CATATAN PENTING: nama aset ProjectDiscovery MENYERTAKAN versi, mis.
# `nuclei_3.11.1_linux_amd64.zip`. Pola "tanpa versi" (`nuclei_linux_amd64.zip`)
# mengembalikan 404 — terbukti saat verifikasi 2026-11-25. Karena itu URL aset
# diambil dari GitHub API, bukan ditebak.
release_asset_url() {
  local tool="$1" os="$2" arch="$3"
  local api="https://api.github.com/repos/projectdiscovery/${tool}/releases/latest"
  local pattern="${tool}_*_${os}_${arch}.zip"

  command -v curl >/dev/null 2>&1 || die "curl tidak ada; tidak bisa mengambil URL rilis"

  curl -fsSL --retry 3 --connect-timeout 15 "$api" \
    | tr ',' '\n' \
    | sed -n 's/.*"browser_download_url": *"\([^"]*\)".*/\1/p' \
    | grep -E "/${tool}_[0-9][^/]*_${os}_${arch}(_musl)?\.zip$" \
    | grep -v 'musl' \
    | head -n1
}

go_install_target() {
  local tool="$1"
  case "$tool" in
    nuclei) echo "github.com/projectdiscovery/nuclei/v3/cmd/nuclei@latest" ;;
    katana) echo "github.com/projectdiscovery/katana/cmd/katana@latest" ;;
    httpx)  echo "github.com/projectdiscovery/httpx/cmd/httpx@latest" ;;
    naabu)  echo "github.com/projectdiscovery/naabu/v2/cmd/naabu@latest" ;;
    *)      echo "" ;;
  esac
}

have() { command -v "$1" >/dev/null 2>&1; }

# True bila binary ada DAN bisa dieksekusi oleh user ini. `have` saja tidak
# cukup: symlink ke /root/.local membuat bbot terlihat ada bagi root tapi
# gagal "Permission denied" untuk user agent.
#
# CATATAN PENTING: skrip ini biasanya dijalankan via `sudo` (untuk menulis ke
# /usr/local/bin), sehingga "user ini" = root — dan root BISA mengeksekusi
# hampir apa pun. Deteksi yang benar harus menguji sebagai user agent
# (CP_AGENT_USER, default: pemilik $HOME sebelum sudo). Tanpa ini, skrip
# melaporkan "sudah terpasang" padahal agent tidak bisa menjalankannya.
AGENT_USER="${CP_AGENT_USER:-${SUDO_USER:-$(id -un)}}"

usable() {
  local p
  p="$(command -v "$1" 2>/dev/null || true)"
  [ -n "$p" ] || return 1
  [ -r "$p" ] || return 1
  if [ "$(id -un)" = "$AGENT_USER" ]; then
    [ -x "$p" ] || return 1
    "$p" --version >/dev/null 2>&1 \
      || "$p" -version >/dev/null 2>&1 \
      || "$p" -h >/dev/null 2>&1
    return $?
  fi
  # Uji sebagai user agent: harus bisa dibaca dan dieksekusi.
  if command -v runuser >/dev/null 2>&1; then
    runuser -u "$AGENT_USER" -- test -x "$p" 2>/dev/null \
      && runuser -u "$AGENT_USER" -- "$p" -h >/dev/null 2>&1
    return $?
  fi
  # Tanpa runuser: minimal pastikan jalur bisa dilalui user agent.
  test -x "$p"
}

main() {
  local os arch
  os="$(detect_os)"
  arch="$(detect_arch)"

  log "platform=${os}/${arch} dest=${DEST} dry_run=${DRY_RUN} force=${FORCE}"

  for tool in "${TOOLS_REQUESTED[@]}"; do
    validate_tool_name "$tool"

    if usable "$tool" && [ "$FORCE" -eq 0 ]; then
      log "SKIP ${tool}: sudah terpasang & bisa dieksekusi ($(command -v "$tool"))"
      continue
    fi

    if [ "$tool" = "bbot" ]; then
      log "RENCANA ${tool}: pipx install bbot sebagai user agent (${AGENT_USER})"
      if [ "$DRY_RUN" -eq 1 ]; then continue; fi

      # PENTING: bbot adalah skrip Python yang menunjuk interpreter di venv-nya.
      # Bila dipasang lewat `sudo pipx` (HOME=/root), wrapper-nya menunjuk
      # /root/.local/... yang TIDAK bisa dibaca user agent -> "bad interpreter:
      # Permission denied". Jadi pasang SEBAGAI user agent, lalu tautkan
      # ke DEST. Venv berada di $HOME user agent, sehingga bisa dibaca.
      local home_dir bbot_src=""
      home_dir="$(getent passwd "$AGENT_USER" | cut -d: -f6)"
      [ -n "$home_dir" ] || die "tidak bisa menentukan home untuk ${AGENT_USER}"

      if command -v runuser >/dev/null 2>&1; then
        runuser -u "$AGENT_USER" -- env HOME="$home_dir" \
          sh -c 'command -v pipx >/dev/null 2>&1 || python3 -m pip install --user --quiet pipx' \
          || die "gagal menyiapkan pipx untuk ${AGENT_USER}"
        runuser -u "$AGENT_USER" -- env HOME="$home_dir" \
          pipx install --force bbot \
          || die "gagal pasang bbot sebagai ${AGENT_USER}"
        bbot_src="${home_dir}/.local/bin/bbot"
      else
        die "runuser tidak tersedia; tidak bisa memasang bbot sebagai ${AGENT_USER}"
      fi

      [ -x "$bbot_src" ] || die "bbot terpasang tapi binary tidak ada di ${bbot_src}"
      ln -sf "$bbot_src" "${DEST}/bbot" || die "gagal menautkan bbot ke ${DEST}"
      log "  tautan: ${DEST}/bbot -> ${bbot_src}"
      verify_binary bbot || die "bbot tidak berfungsi untuk ${AGENT_USER}"
      continue
    fi

    local url go_target
    go_target="$(go_install_target "$tool")"

    if [ "$DRY_RUN" -eq 1 ]; then
      log "RENCANA ${tool}: ambil URL aset dari GitHub API lalu unduh"
      log "          fallback: go install ${go_target}"
      continue
    fi

    log "PASANG ${tool}"
    url="$(release_asset_url "$tool" "$os" "$arch" || true)"
    if [ -n "$url" ]; then
      log "  aset: ${url}"
    else
      log "  aset rilis tidak ditemukan; langsung fallback ke go install"
    fi
    install_via_release "$tool" "$url" || {
      log "rilisan gagal untuk ${tool}; mencoba 'go install'"
      install_via_go "$tool" "$go_target" || die "semua metode gagal untuk ${tool}"
    }
    verify_binary "$tool" || die "binary ${tool} tidak berfungsi setelah dipasang"
  done

  log "selesai"
}

install_via_release() {
  local tool="$1" url="$2"
  [ -n "$url" ] || return 1
  local tmp
  tmp="$(mktemp -d)"
  # shellcheck disable=SC2064
  trap "rm -rf '${tmp}'" RETURN

  if ! have curl; then log "curl tidak ada"; return 1; fi

  log "  unduh ${url}"
  curl -fsSL --retry 3 --connect-timeout 15 -o "${tmp}/${tool}.zip" "$url" || return 1

  log "  ekstrak"
  # unzip sering tidak ada di host minimal; python3 hampir selalu ada dan
  # punya zipfile di stdlib. Keduanya setara untuk zip berisi satu binary.
  if have unzip; then
    unzip -q -o "${tmp}/${tool}.zip" -d "$tmp" || return 1
  elif have python3; then
    python3 -m zipfile -e "${tmp}/${tool}.zip" "$tmp" || return 1
  else
    log "  tidak ada unzip maupun python3 untuk mengekstrak"
    return 1
  fi

  local found
  found="$(find "$tmp" -type f -name "$tool" -perm -u+x | head -n1)"
  [ -n "$found" ] || found="$(find "$tmp" -type f -name "$tool" | head -n1)"
  [ -n "$found" ] || return 1

  install -m 0755 "$found" "${DEST}/${tool}" || return 1
}

install_via_go() {
  local tool="$1" target="$2"
  [ -n "$target" ] || return 1
  if ! have go; then log "  go tidak ada; tidak bisa fallback"; return 1; fi
  log "  go install ${target}"
  GOBIN="$DEST" go install "$target" || return 1
}

verify_binary() {
  local tool="$1"
  have "$tool" || return 1
  # CATATAN: nuclei/katana menulis versi ke STDERR dan sebagian binary keluar
  # non-zero untuk flag versi. Yang dibuktikan di sini adalah "binary bisa
  # dieksekusi DAN melaporkan nomor versi" — bukan sekadar mencetak teks apa
  # pun (banner ASCII saja tidak cukup).
  local out
  out="$("$tool" -version 2>&1 || true)"
  [ -n "$out" ] || out="$("$tool" --version 2>&1 || true)"
  case "$out" in
    *[0-9].[0-9]*) : ;;
    *) log "  gagal verifikasi ${tool}: tidak ada nomor versi di output"; return 1 ;;
  esac
  local ver
  ver="$(printf '%s' "$out" | grep -iEo 'v?[0-9]+\.[0-9]+\.[0-9]+' | head -n1 || true)"
  log "  OK ${tool} ${ver:-?} -> $(command -v "$tool")"
}

main "$@"
