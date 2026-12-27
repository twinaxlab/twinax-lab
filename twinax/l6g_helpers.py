"""Desktop helper packs, for Windows and Linux only (never macOS, owner): a small download that makes the
console and capture links of twinax open in the programs already on the user's own computer.

    telnet://host:port                      PuTTY, SecureCRT, KiTTY, or the system's telnet in a terminal
    vnc://host:port                         a VNC viewer (TigerVNC, TightVNC, RealVNC, UltraVNC, Remmina, virt-viewer)
    spice://host:port                       virt-viewer (remote-viewer)
    rdp://full%20address=s:host:port        the system's Remote Desktop client (mstsc; xfreerdp or Remmina on Linux)
    capture://host[:port]/<ticket>[?s=1]    Wireshark, reading the live capture the ticket opens (l6g_routes)

Each pack registers the handlers for the signed-in user only (no administrator rights; HKCU on Windows, xdg on Linux) and
has an uninstaller. The handler checks every link part against a strict pattern before anything is started, and starts
programs with argument lists, never through a shell line: a link on any web page cannot make it run anything else.
Review 12-05: a host never starts with "-" (no option injection into the program), a link with a newline or any control
character is refused whole, and a capture link is followed only to the server the pack was downloaded from (the pack
carries that address), so a link on another site cannot point the user's Wireshark at a server of its choosing.
"""
import io, re, zipfile

SCHEMES = ("telnet", "vnc", "spice", "rdp", "capture")
FIXED_TIME = (2026, 1, 1, 0, 0, 0)                  # the same bytes every time: a download can be compared
HOST = r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9][A-Za-z0-9.\-]{0,252})"     # first character never "-": no option injection
WHERE_OK = re.compile(HOST + r"(:\d{1,5})?")                           # host[:port] of a server, as a page reaches it

WIN_HELPER = r"""# twinax lab helper: opens telnet://, vnc://, spice://, rdp:// and capture:// links in programs on this computer.
param([string]$Link)
$ErrorActionPreference = "Stop"
$Server = '@SERVER@'
$Pin = '@PIN@'
function Fail($text) { Add-Type -AssemblyName PresentationFramework; [System.Windows.MessageBox]::Show($text, "twinax lab") | Out-Null; exit 1 }
function Find-Program([string[]]$names) {
  $roots = @($env:ProgramFiles, ${env:ProgramFiles(x86)}, "$env:LOCALAPPDATA\Programs") | Where-Object { $_ }
  foreach ($n in $names) {
    $c = Get-Command $n -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    foreach ($r in $roots) {
      $hit = Get-ChildItem -Path $r -Filter $n -Recurse -Depth 3 -ErrorAction SilentlyContinue | Select-Object -First 1
      if ($hit) { return $hit.FullName }
    }
  }
  return $null
}
if ($Link -match '[\x00-\x1F\x7F]') { Fail "Not a twinax link." }
if ($Link -notmatch '^(telnet|vnc|spice|rdp|capture)://(.+)\z') { Fail "Not a twinax link: $Link" }
$scheme = $Matches[1]; $rest = [uri]::UnescapeDataString($Matches[2]).TrimEnd('/')
if ($rest -match '[\x00-\x1F\x7F]') { Fail "Not a twinax link." }
if ($scheme -eq "rdp" -and $rest -match '^full address=s:(.+)$') { $rest = $Matches[1] }
if ($scheme -eq "capture") {
  if ($rest -notmatch '^(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9][A-Za-z0-9.\-]{0,252})(:(\d{1,5}))?/([A-Za-z0-9_\-]{16,128})(\?s=1)?\z') { Fail "Not a valid capture link." }
  $h = $Matches[1]; $port = $Matches[3]; $ticket = $Matches[4]; $proto = $(if ($Matches[5]) { "https" } else { "http" })
  if (-not $Server -or "$h$(if ($port) { ":$port" })" -ne $Server) { Fail "This capture link is not for $Server, the twinax lab server this helper came from." }
  $url = "${proto}://$h$(if ($port) { ":$port" })/api/twinax/l6g/capture/stream?t=$ticket"
  $ws = Find-Program @("Wireshark.exe")
  if (-not $ws) { Fail "Wireshark is not installed on this computer (wireshark.org)." }
  $curl = Find-Program @("curl.exe")
  if (-not $curl) { Fail "curl.exe is missing (it comes with Windows 10 and later)." }
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = $env:ComSpec
  if ($proto -eq "https" -and -not $Pin) { Fail "This helper pack has no key of the server's certificate: download it again from the server's https page." }
  $pinned = $(if ($proto -eq "https") { "--pinnedpubkey sha256//$Pin " } else { "" })
  $psi.Arguments = "/c `"`"$curl`" -s -N -k $pinned`"$url`" | `"$ws`" -k -i -`""
  $psi.WindowStyle = "Hidden"; $psi.CreateNoWindow = $true
  $c = [System.Diagnostics.Process]::Start($psi)
  # curl notices a closed Wireshark only at the next packet: ended with it, or a quiet cable's capture goes on at the server
  for ($i = 0; $i -lt 60 -and -not $w -and -not $c.HasExited; $i++) {
    Start-Sleep -Milliseconds 250
    $w = Get-CimInstance Win32_Process -Filter "ParentProcessId=$($c.Id) AND Name='Wireshark.exe'"
  }
  if ($w) { Wait-Process -Id $w.ProcessId -ErrorAction SilentlyContinue; Start-Process -Wait -WindowStyle Hidden taskkill.exe -ArgumentList "/T /F /PID $($c.Id)" }
  exit 0
}
if ($rest -notmatch '^(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9][A-Za-z0-9.\-]{0,252}):(\d{1,5})\z') { Fail "Not a valid $scheme link: $Link" }
$h = $Matches[1]; $port = [int]$Matches[2]
if ($port -lt 1 -or $port -gt 65535) { Fail "Not a valid port: $port" }
switch ($scheme) {
  "telnet" {
    $p = Find-Program @("putty.exe"); if ($p) { Start-Process $p -ArgumentList @("-telnet", $h, "-P", "$port"); break }
    $p = Find-Program @("kitty.exe"); if ($p) { Start-Process $p -ArgumentList @("-telnet", $h, "-P", "$port"); break }
    $p = Find-Program @("SecureCRT.exe"); if ($p) { Start-Process $p -ArgumentList @("/T", "/TELNET", $h, "$port"); break }
    $p = Find-Program @("telnet.exe"); if ($p) { Start-Process $p -ArgumentList @($h.Trim("[]".ToCharArray()), "$port"); break }
    Fail "No telnet program found: install PuTTY (putty.org), or turn on the Windows Telnet Client."
  }
  "vnc" {
    foreach ($n in @("vncviewer.exe", "tvnviewer.exe", "vncviewer64.exe", "uvnc_viewer.exe")) {
      $p = Find-Program @($n); if ($p) { Start-Process $p -ArgumentList @("${h}::$port"); exit 0 }
    }
    $p = Find-Program @("remote-viewer.exe"); if ($p) { Start-Process $p -ArgumentList @("vnc://${h}:$port"); break }
    Fail "No VNC viewer found: install TigerVNC, TightVNC or RealVNC Viewer."
  }
  "spice" {
    $p = Find-Program @("remote-viewer.exe"); if ($p) { Start-Process $p -ArgumentList @("spice://${h}:$port"); break }
    Fail "No SPICE viewer found: install virt-viewer."
  }
  "rdp" { Start-Process "$env:SystemRoot\System32\mstsc.exe" -ArgumentList @("/v:${h}:$port") }
}
"""

WIN_INSTALL = r"""# Registers the twinax lab helper for this Windows user (no administrator rights needed).
$ErrorActionPreference = "Stop"
$dir = Join-Path $env:LOCALAPPDATA "twinax"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
Copy-Item -Force (Join-Path $PSScriptRoot "twinax-helper.ps1") $dir
$cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$dir\twinax-helper.ps1`" `"%1`""
foreach ($s in @(SCHEMES)) {
  $k = "HKCU:\Software\Classes\$s"
  New-Item -Force -Path "$k\shell\open\command" | Out-Null
  Set-ItemProperty -Path $k -Name "(default)" -Value "URL:$s (twinax lab)"
  Set-ItemProperty -Path $k -Name "URL Protocol" -Value ""
  Set-ItemProperty -Path "$k\shell\open\command" -Name "(default)" -Value $cmd
}
Write-Host "twinax lab links now open in your own programs. Uninstall with uninstall.cmd."
"""

WIN_UNINSTALL = r"""$ErrorActionPreference = "SilentlyContinue"
foreach ($s in @(SCHEMES)) {
  $k = "HKCU:\Software\Classes\$s\shell\open\command"
  if ((Get-ItemProperty -Path $k)."(default)" -like "*twinax-helper.ps1*") { Remove-Item -Recurse -Force "HKCU:\Software\Classes\$s" }
}
Remove-Item -Recurse -Force (Join-Path $env:LOCALAPPDATA "twinax")
Write-Host "twinax lab helper removed."
"""

WIN_CMD = "@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File \"%~dp0{script}\"\r\npause\r\n"

LINUX_HELPER = r"""#!/bin/sh
# twinax lab helper: opens telnet://, vnc://, spice://, rdp:// and capture:// links in programs on this computer.
link="$1"
server='@SERVER@'
pin='@PIN@'
# said on the terminal always, and as a notification where the desktop shows them (a machine with notify-send but no
# notification service lost the message: lane proof 12-07)
say() { echo "twinax lab: $1" >&2; command -v notify-send >/dev/null 2>&1 && notify-send "twinax lab" "$1" 2>/dev/null; exit 1; }
first() { for p in "$@"; do command -v "$p" >/dev/null 2>&1 && { echo "$p"; return 0; }; done; return 1; }
term() {   # run a command in a terminal window, the desktop's own first
  t=$(first x-terminal-emulator ptyxis gnome-terminal kgx konsole xfce4-terminal mate-terminal tilix alacritty kitty xterm) || say "No terminal program found."
  case "$t" in
    ptyxis) exec "$t" --new-window -- "$@" ;;
    gnome-terminal|kgx|mate-terminal|tilix) exec "$t" -- "$@" ;;
    xfce4-terminal) exec "$t" -x "$@" ;;      # its -e takes one string, not the words (audit 12-13, C2-21)
    *) exec "$t" -e "$@" ;;
  esac
}
case "$link" in *[![:print:]]*) say "Not a twinax link." ;; esac     # a newline or control character: grep reads lines
scheme=${link%%://*}
rest=$(printf '%s' "${link#*://}" | sed 's/%20/ /g; s#/*$##')
hostpat='^(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9][A-Za-z0-9.-]{0,252})'
case "$scheme" in
  capture)
    printf '%s' "$rest" | grep -Eq "$hostpat(:[0-9]{1,5})?/[A-Za-z0-9_-]{16,128}(\?s=1)?\$" || say "Not a valid capture link."
    proto=http; case "$rest" in *'?s=1') proto=https; rest=${rest%\?s=1};; esac
    where=${rest%%/*}; ticket=${rest##*/}
    low() { printf '%s' "$1" | tr 'A-Z' 'a-z'; }
    [ -n "$server" ] && [ "$(low "$where")" = "$(low "$server")" ] || say "This capture link is not for $server, the twinax lab server this helper came from."
    ws=$(first wireshark) || say "Wireshark is not installed on this computer."
    command -v curl >/dev/null 2>&1 || say "curl is not installed on this computer."
    # curl notices a closed Wireshark only at the next packet: it says its number first and is ended with it, or a quiet
    # cable's capture goes on at the server
    live() { sh -c 'echo $$; exec curl -s -N "$@"' sh "$@" | { read -r c; "$ws" -k -i -; kill "$c" 2>/dev/null; }; }
    # -k: the server's own certificate is self-made; the pin is its key, so only that server is read (audit 12-13, C2-22)
    if [ "$proto" = https ]; then
      [ -n "$pin" ] || say "This helper pack has no key of the server's certificate: download it again from the server's https page."
      live -k --pinnedpubkey "sha256//$pin" "$proto://$where/api/twinax/l6g/capture/stream?t=$ticket" &
    else
      live "$proto://$where/api/twinax/l6g/capture/stream?t=$ticket" &
    fi
    exit 0 ;;
  rdp) rest=${rest#full address=s:} ;;
  telnet|vnc|spice) ;;
  *) say "Not a twinax link: $link" ;;
esac
printf '%s' "$rest" | grep -Eq "$hostpat:[0-9]{1,5}\$" || say "Not a valid $scheme link: $link"
host=${rest%:*}; port=${rest##*:}
[ "$port" -ge 1 ] && [ "$port" -le 65535 ] || say "Not a valid port: $port"
case "$scheme" in
  telnet)
    if p=$(first putty); then exec "$p" -telnet "$host" -P "$port"; fi
    command -v telnet >/dev/null 2>&1 || say "The telnet program is not installed (package telnet)."
    term telnet "$(printf '%s' "$host" | tr -d '[]')" "$port" ;;      # telnet takes an IPv6 address bare
  vnc)
    if p=$(first vncviewer xtigervncviewer tigervnc); then exec "$p" "$host::$port"; fi
    if p=$(first remote-viewer); then exec "$p" "vnc://$host:$port"; fi
    if p=$(first remmina); then exec "$p" -c "vnc://$host:$port"; fi
    if p=$(first krdc vinagre); then exec "$p" "vnc://$host:$port"; fi
    say "No VNC viewer found: install TigerVNC, Remmina or virt-viewer." ;;
  spice)
    if p=$(first remote-viewer); then exec "$p" "spice://$host:$port"; fi
    say "No SPICE viewer found: install virt-viewer." ;;
  rdp)
    if p=$(first xfreerdp3 xfreerdp sdl-freerdp3 sdl-freerdp); then exec "$p" "/v:$host:$port" /cert:ignore /dynamic-resolution; fi
    if p=$(first remmina); then exec "$p" -c "rdp://$host:$port"; fi
    if p=$(first krdc); then exec "$p" "rdp://$host:$port"; fi
    say "No remote desktop client found: install Remmina or FreeRDP." ;;
esac
"""

LINUX_DESKTOP = """[Desktop Entry]
Type=Application
Name=twinax lab links
Comment=Opens twinax lab console and capture links
Exec={bin} %u
NoDisplay=true
Terminal=false
MimeType={mimes}
"""

LINUX_INSTALL = r"""#!/bin/sh
# Registers the twinax lab helper for this Linux user (no root needed).
set -e
here=$(cd "$(dirname "$0")" && pwd)
bin="$HOME/.local/bin/twinax-helper"; apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$HOME/.local/bin" "$apps"
install -m 755 "$here/twinax-helper" "$bin"
sed "s#{bin}#$bin#" "$here/twinax-helper.desktop" > "$apps/twinax-helper.desktop"
for s in SCHEMES; do xdg-mime default twinax-helper.desktop "x-scheme-handler/$s" 2>/dev/null || true; done
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$apps" 2>/dev/null || true
echo "twinax lab links now open in your own programs. Uninstall with ./uninstall.sh"
"""

LINUX_UNINSTALL = r"""#!/bin/sh
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
rm -f "$HOME/.local/bin/twinax-helper" "$apps/twinax-helper.desktop"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$apps" 2>/dev/null || true
echo "twinax lab helper removed."
"""

README = {"windows": """twinax lab helper for Windows

Makes twinax lab's console and capture links open in the programs on your own computer:
  text consoles   PuTTY, KiTTY, SecureCRT or the Windows telnet client
  screens         TigerVNC, TightVNC, RealVNC or UltraVNC viewer; virt-viewer for SPICE
  remote desktop  the Windows Remote Desktop client
  live captures   Wireshark

Install: unpack this folder, double-click install.cmd. Nothing needs administrator rights; only your own account changes.
Remove:  double-click uninstall.cmd.
In twinax lab: Settings > Consoles > "In my own terminal app".
Live captures open only from the twinax lab server this helper was downloaded from.
""", "linux": """twinax lab helper for Linux

Makes twinax lab's console and capture links open in the programs on your own computer:
  text consoles   telnet in your desktop's terminal (or PuTTY)
  screens         TigerVNC, Remmina, virt-viewer or KRDC
  remote desktop  FreeRDP, Remmina or KRDC
  live captures   Wireshark (with curl)

Install: unpack, then run ./install.sh (no root needed; only your own account changes).
Remove:  ./uninstall.sh
In twinax lab: Settings > Consoles > "In my own terminal app".
Live captures open only from the twinax lab server this helper was downloaded from.
"""}


def _add(z, name, text, mode=0o644):
    zi = zipfile.ZipInfo("twinax-helper/" + name, FIXED_TIME)
    zi.external_attr = (0o100000 | mode) << 16
    zi.compress_type = zipfile.ZIP_DEFLATED
    z.writestr(zi, text)


def pin_of(cert):
    """The sha256 of a PEM certificate's public key, base64, as curl's --pinnedpubkey takes it; "" when unreadable."""
    import base64, hashlib, ssl, subprocess
    try:
        der = subprocess.run(["openssl", "x509", "-in", cert, "-noout", "-pubkey"], capture_output=True, timeout=10, check=True).stdout
        der = subprocess.run(["openssl", "pkey", "-pubin", "-outform", "DER"], input=der, capture_output=True, timeout=10, check=True).stdout
    except (OSError, subprocess.SubprocessError, TypeError):
        return ""
    return base64.b64encode(hashlib.sha256(der).digest()).decode() if der else ""


def pack(os_name, server=None, pin=""):
    """The helper pack for `os_name` ("windows" or "linux") as zip bytes; `server` = host[:port] the pack was downloaded
    from, the one server its capture links may name (None: capture links are refused); `pin` = its certificate's key
    (pin_of): an https capture link is read from that key only. Anything else: ValueError."""
    if server is not None and not WHERE_OK.fullmatch(str(server)):
        raise ValueError("the server's address is not one a helper can name")
    if not re.fullmatch(r"[A-Za-z0-9+/=]{0,64}", pin or ""):
        raise ValueError("bad certificate key")
    srv = str(server or "")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        if os_name == "windows":
            ps = ", ".join(f'"{s}"' for s in SCHEMES)
            crlf = lambda t: t.replace("\r\n", "\n").replace("\n", "\r\n")
            _add(z, "twinax-helper.ps1", crlf(WIN_HELPER.replace("@SERVER@", srv).replace("@PIN@", pin or "")))
            _add(z, "install.ps1", crlf(WIN_INSTALL.replace("@(SCHEMES)", f"@({ps})")))
            _add(z, "uninstall.ps1", crlf(WIN_UNINSTALL.replace("@(SCHEMES)", f"@({ps})")))
            _add(z, "install.cmd", WIN_CMD.format(script="install.ps1"))
            _add(z, "uninstall.cmd", WIN_CMD.format(script="uninstall.ps1"))
            _add(z, "README.txt", crlf(README["windows"]))
        elif os_name == "linux":
            _add(z, "twinax-helper", LINUX_HELPER.replace("@SERVER@", srv).replace("@PIN@", pin or ""), 0o755)
            _add(z, "twinax-helper.desktop", LINUX_DESKTOP.format(bin="{bin}", mimes="".join(f"x-scheme-handler/{s};" for s in SCHEMES)))
            _add(z, "install.sh", LINUX_INSTALL.replace("SCHEMES", " ".join(SCHEMES)), 0o755)
            _add(z, "uninstall.sh", LINUX_UNINSTALL, 0o755)
            _add(z, "README.txt", README["linux"])
        else:
            raise ValueError("helper packs are for windows and linux")
    return buf.getvalue()
