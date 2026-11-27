#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import threading
from dataclasses import dataclass, field
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

APP_ID = "org.leleya.VrManagerGtk"

HOME = Path.home()
STEAM = HOME / ".local/share/Steam"
STEAMAPPS = STEAM / "steamapps"
COMPATDATA = STEAMAPPS / "compatdata"
CONFIG_DIR = HOME / ".config/vr-manager"
VERSION = "0.1.0"
PROFILES_JSON = CONFIG_DIR / "profiles.json"
SETTINGS_JSON = CONFIG_DIR / "settings.json"
OPENXR_ACTIVE = HOME / ".config/openxr/1/active_runtime.json"
OPENVR_PATHS = HOME / ".config/openvr/openvrpaths.vrpath"
XRIZER_ROOT = Path("/opt/xrizer")
ST_OPENVR_ROOT = Path("/usr/share/st-openvr")
MONADO_SOCK = Path(f"/run/user/{os.getuid()}/monado_comp_ipc")

VR_KEY = "Software\\\\Wine\\\\VR"
VR_EXTS = (
    "VK_KHR_external_memory_capabilities "
    "VK_KHR_get_physical_device_properties2 "
    "VK_KHR_external_semaphore_capabilities"
)

def read_text(path: Path | str) -> str:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""

def have(cmd: str) -> bool:
    return shutil.which(cmd) is not None

def pids_named(*names: str) -> list[int]:
    wanted = set(names)
    out: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / "comm").read_text().strip()
        except OSError:
            continue
        if comm in wanted:
            out.append(int(entry.name))
    return out

def run_capture(argv: list[str], timeout: int = 20) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except FileNotFoundError:
        return 127, f"命令不存在: {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, "超时"

@dataclass
class Gpu:
    pci: str
    card: str
    vendor_id: str
    device_id: str
    name: str
    driver: str
    power: str
    boot_vga: bool
    connected_outputs: int
    render_node: str

PCI_IDS = Path("/usr/share/hwdata/pci.ids")
_pci_ids_cache: dict[tuple[str, str], str] | None = None

def _load_pci_ids() -> dict[tuple[str, str], str]:
    global _pci_ids_cache
    if _pci_ids_cache is not None:
        return _pci_ids_cache
    table: dict[tuple[str, str], str] = {}
    if not PCI_IDS.exists():
        _pci_ids_cache = table
        return table
    vendor = ""
    vendor_name = ""
    for line in PCI_IDS.read_text(errors="replace").splitlines():
        if not line or line.startswith("#"):
            continue
        if line.startswith("\t\t"):
            continue
        if line.startswith("\t"):
            parts = line.strip().split("  ", 1)
            if len(parts) >= 2 and vendor:
                table[(vendor, parts[0].lower())] = parts[1].strip()
            continue
        parts = line.split("  ", 1)
        if len(parts) == 2 and len(parts[0]) == 4:
            vendor = parts[0].lower()
            vendor_name = parts[1].strip()
            table[(vendor, "")] = vendor_name
    _pci_ids_cache = table
    return table

def _pci_name(vendor_id: str, device_id: str, pci: str) -> str:
    vid = vendor_id.lower().replace("0x", "")
    did = device_id.lower().replace("0x", "")
    table = _load_pci_ids()
    vname = table.get((vid, ""), vid)
    dname = table.get((vid, did), "")
    if dname:
        return f"{vname} {dname}"
    return f"{vname} [{pci}]"

def discover_gpus() -> list[Gpu]:
    gpus: list[Gpu] = []
    for card_dir in sorted(Path("/sys/class/drm").iterdir()):
        if not re.fullmatch(r"card\d+", card_dir.name):
            continue
        dev = card_dir / "device"
        if not dev.exists():
            continue
        vendor = read_text(dev / "vendor")
        if not vendor:
            continue
        device = read_text(dev / "device")
        pci = Path(os.path.realpath(dev)).name
        driver = ""
        drv_link = dev / "driver"
        if drv_link.exists():
            driver = Path(os.path.realpath(drv_link)).name
        connected = 0
        for conn in card_dir.glob("*-*"):
            if read_text(conn / "status") == "connected":
                connected += 1
        render = ""
        for node in Path("/sys/class/drm").glob("renderD[0-9]*"):
            node_dev = Path(os.path.realpath(node / "device"))
            if node_dev.name == pci:
                render = node.name
                break
        gpus.append(
            Gpu(
                pci=pci,
                card=card_dir.name,
                vendor_id=vendor,
                device_id=device,
                name=_pci_name(vendor, device, pci),
                driver=driver,
                power=read_text(Path("/sys/bus/pci/devices") / pci / "power/runtime_status") or "?",
                boot_vga=read_text(dev / "boot_vga") == "1",
                connected_outputs=connected,
                render_node=render,
            )
        )
    return gpus

@dataclass
class RuntimeState:
    monado_installed: bool
    wivrn_installed: bool
    monado_running: bool
    wivrn_running: bool
    socket_present: bool
    active_runtime_path: str
    active_runtime_name: str
    active_runtime_lib: str
    active_runtime_ok: bool
    xrizer_ok: bool
    st_openvr_ok: bool
    protontricks: bool
    prime_run: bool

def runtime_state() -> RuntimeState:
    name = lib = ""
    ok = False
    if OPENXR_ACTIVE.exists():
        try:
            data = json.loads(OPENXR_ACTIVE.read_text())
            rt = data.get("runtime", {})
            name = rt.get("name", "")
            lib = rt.get("library_path", "")
            ok = bool(lib) and Path(lib).exists()
        except (OSError, json.JSONDecodeError):
            pass
    return RuntimeState(
        monado_installed=have("monado-service"),
        wivrn_installed=have("wivrn-server"),
        monado_running=bool(pids_named("monado-service")),
        wivrn_running=bool(pids_named("wivrn-server")),
        socket_present=MONADO_SOCK.exists(),
        active_runtime_path=str(OPENXR_ACTIVE),
        active_runtime_name=name,
        active_runtime_lib=lib,
        active_runtime_ok=ok,
        xrizer_ok=(XRIZER_ROOT / "bin/linux64/vrclient.so").exists(),
        st_openvr_ok=(ST_OPENVR_ROOT / "bin/linux64/vrclient.so").exists(),
        protontricks=have("protontricks"),
        prime_run=have("prime-run"),
    )

@dataclass
class Profile:
    name: str
    runtime: str = "monado"
    command: str = "monado-service"
    use_prime: bool = True
    env: dict[str, str] = field(default_factory=dict)
    args: str = ""

    @staticmethod
    def defaults() -> list["Profile"]:
        return [
            Profile(
                name="Monado 虚拟头显",
                runtime="monado",
                command="monado-service",
                use_prime=True,
                env={
                    "DISPLAY": ":0",
                    "SDL_VIDEODRIVER": "x11",
                    "XRT_COMPOSITOR_FORCE_XCB": "1",
                    "QWERTY_ENABLE": "1",
                    "XRT_DEBUG_GUI": "1",
                },
            ),
            Profile(
                name="WiVRn 无线串流",
                runtime="wivrn",
                command="wivrn-dashboard",
                use_prime=True,
                env={},
            ),
        ]

def app_icon_name() -> str:
    display = Gdk.Display.get_default()
    if display is not None:
        theme = Gtk.IconTheme.get_for_display(display)
        if theme.has_icon("vr-manager-gtk"):
            return "vr-manager"
    return "applications-games-symbolic"


def load_settings() -> dict:
    if SETTINGS_JSON.exists():
        try:
            return json.loads(SETTINGS_JSON.read_text())
        except (OSError, json.JSONDecodeError):
            pass
    return {}


def save_settings(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_JSON.write_text(json.dumps(data, indent=2, ensure_ascii=False))


def load_profiles() -> list[Profile]:
    if PROFILES_JSON.exists():
        try:
            raw = json.loads(PROFILES_JSON.read_text())
            return [Profile(**item) for item in raw]
        except (OSError, json.JSONDecodeError, TypeError):
            pass
    return Profile.defaults()

def save_profiles(profiles: list[Profile]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    PROFILES_JSON.write_text(
        json.dumps([p.__dict__ for p in profiles], indent=2, ensure_ascii=False)
    )

def profile_argv(p: Profile) -> list[str]:
    argv: list[str] = []
    if p.use_prime and have("prime-run"):
        argv.append("prime-run")
    argv += shlex.split(p.command)
    argv += shlex.split(p.args)
    return argv

@dataclass
class Prefix:
    appid: str
    name: str
    pfx: Path | None
    proton: str = ""

    @property
    def has_container(self) -> bool:
        return self.pfx is not None and self.pfx.is_dir()

    @property
    def user_reg(self) -> Path:
        return self.pfx / "user.reg"

    @property
    def drive_c(self) -> Path:
        return self.pfx / "drive_c"

def steam_libraries() -> list[Path]:
    libs = [STEAM]
    vdf = STEAM / "steamapps/libraryfolders.vdf"
    if vdf.exists():
        try:
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(errors="replace")):
                path = Path(m.group(1))
                if path not in libs:
                    libs.append(path)
        except OSError:
            pass
    return libs

def discover_prefixes() -> list[Prefix]:
    out: list[Prefix] = []
    seen: set[str] = set()
    for lib in steam_libraries():
        steamapps = lib / "steamapps"
        compatdata = steamapps / "compatdata"
        for manifest in sorted(steamapps.glob("appmanifest_*.acf")):
            appid = manifest.stem.replace("appmanifest_", "")
            if appid in seen:
                continue
            seen.add(appid)
            m = re.search(r'"name"\s+"([^"]*)"', manifest.read_text(errors="replace"))
            pfx = compatdata / appid / "pfx"
            info = read_text(compatdata / appid / "config_info").splitlines()
            out.append(
                Prefix(
                    appid=appid,
                    name=(m.group(1) if m else f"appid {appid}"),
                    pfx=pfx if pfx.is_dir() else None,
                    proton=info[0] if info else "",
                )
            )
    return out

def reg_section(text: str, key: str) -> str:
    idx = text.find(f"[{key}]")
    if idx < 0:
        return ""
    end = text.find("\n\n", idx)
    return text[idx:end if end > 0 else len(text)]

def reg_values(section: str) -> dict[str, str]:
    vals: dict[str, str] = {}
    for line in section.splitlines():
        m = re.match(r'"([^"]+)"=(.*)', line)
        if m:
            vals[m.group(1)] = m.group(2)
    return vals

@dataclass
class Check:
    ok: bool
    title: str
    detail: str = ""
    fix: str = ""
    level: str = "normal"

def quick_checks(prefix: Prefix, rs: RuntimeState | None = None) -> list[Check]:
    rs = rs or runtime_state()
    checks: list[Check] = []

    ovp = prefix.drive_c / "users/steamuser/AppData/Local/openvr/openvrpaths.vrpath"
    ovp_txt = read_text(ovp)
    checks.append(
        Check(
            bool(ovp_txt) and "vrclient" in ovp_txt.lower(),
            "openvrpaths.vrpath 指向 C:\\vrclient",
            str(ovp) if ovp_txt else "文件不存在：openvr_api.dll 会报 PathRegistryNotFound",
            "点「应用标准 VR 配置」自动写入",
        )
    )

    vrclient = prefix.drive_c / "vrclient/bin/vrclient_x64.dll"
    checks.append(
        Check(
            vrclient.exists(),
            "Proton VR 桥 vrclient_x64.dll 已部署",
            str(vrclient) if vrclient.exists() else "C:\\vrclient\\bin\\vrclient_x64.dll 缺失",
            "用 Proton 启动过一次该容器（或重装 Proton）后产生",
        )
    )

    wineopenxr = prefix.drive_c / "windows/system32/wineopenxr.dll"
    checks.append(
        Check(
            wineopenxr.exists(),
            "wineopenxr.dll 存在（vrclient 需要它）",
            str(wineopenxr) if wineopenxr.exists() else "缺失：vrclient 会报 InterfaceNotFound",
            "重装/切换 Proton 版本",
        )
    )

    reg = reg_section(read_text(prefix.user_reg), VR_KEY)
    vals = reg_values(reg)

    state_ok = vals.get("state", "").endswith("00000001")
    checks.append(
        Check(state_ok, "注册表 state=1", vals.get("state", "（缺失）"), "点「应用标准 VR 配置」")
    )

    rt_raw = vals.get("PROTON_VR_RUNTIME", "").strip('"')
    rt_so = (Path(rt_raw) / "bin/linux64/vrclient.so") if rt_raw else None
    if rt_so is None:
        rt_ok, rt_detail = False, "PROTON_VR_RUNTIME 未设置"
    elif Path(rt_raw).name == "linux64":
        rt_ok = False
        rt_detail = f"{rt_raw} —— 必须写 runtime 根目录，否则会双重拼接出 .../bin/linux64/bin/linux64/vrclient.so"
    else:
        rt_ok = rt_so.exists()
        rt_detail = f"{rt_raw} → {rt_so}" if rt_ok else f"{rt_raw} 下没有 bin/linux64/vrclient.so"
    checks.append(Check(rt_ok, "PROTON_VR_RUNTIME 指向可用的 vrclient", rt_detail,
                        "填 /opt/xrizer（写根目录，不要写 bin/linux64）"))

    has_ext = "openvr_vulkan_instance_extensions" in vals
    checks.append(
        Check(has_ext, "openvr_vulkan_instance_extensions 已设置",
              vals.get("openvr_vulkan_instance_extensions", "（缺失）")[:120], "点「应用标准 VR 配置」")
    )

    poisoned = [k for k in ("openxr_vulkan_device_extensions", "openxr_vulkan_instance_extensions") if k in vals]
    checks.append(
        Check(
            not poisoned,
            "未设置 openxr_vulkan_* 毒键",
            "未设置 ✓" if not poisoned else "存在：" + ", ".join(poisoned) + " —— 会让 DXVK 在 vkCreateDevice 段错误",
            "删除这两个值（本工具会一并清掉）",
            level="warn" if poisoned else "normal",
        )
    )

    checks.append(
        Check(rs.active_runtime_ok, "当前 OpenXR runtime 可用",
              f"{rs.active_runtime_name} → {rs.active_runtime_lib}" if rs.active_runtime_ok
              else "active_runtime.json 缺失或库不存在",
              "xr-runtime monado | xr-runtime wivrn")
    )
    checks.append(
        Check(rs.socket_present, "runtime 的 IPC socket 存在",
              str(MONADO_SOCK) if rs.socket_present else "没有 socket：runtime 没在跑",
              "先在本程序「机器配置」页启动一个 profile")
    )
    checks.append(
        Check(rs.xrizer_ok, "xrizer（OpenVR→OpenXR 桥）已安装",
              str(XRIZER_ROOT / 'bin/linux64/vrclient.so') if rs.xrizer_ok else "未找到 /opt/xrizer",
              "安装 xrizer 或改用 /usr/share/st-openvr")
    )

    running = rs.monado_running or rs.wivrn_running
    checks.append(
        Check(running, "运行中的 VR runtime",
              ("monado-service" if rs.monado_running else "") +
              (" wivrn-server" if rs.wivrn_running else "") or "无",
              "在「机器配置」页启动一个 profile")
    )
    return checks

def deep_check(prefix: Prefix, timeout: int = 180) -> Check:
    rc, out = run_capture(
        ["protontricks", "-c", 'wine reg query "HKCU\\Software\\Wine\\VR"', prefix.appid],
        timeout=timeout,
    )
    if rc != 0:
        return Check(False, "深度测试：wine reg query 失败", out.strip()[-400:], "检查 protontricks 是否可用")
    has_rt = "PROTON_VR_RUNTIME" in out
    has_state = "state" in out
    return Check(
        has_rt and has_state,
        "深度测试：容器内能读到 VR 注册表",
        ("已读到 PROTON_VR_RUNTIME 与 state" if has_rt and has_state
         else "缺少 " + ("PROTON_VR_RUNTIME " if not has_rt else "") + ("state" if not has_state else "")),
        "点「应用标准 VR 配置」",
    )

OVP_TEMPLATE = """{
   "jsonid": "vrpathreg",
   "runtime": [
      "C:\\\\vrclient\\\\",
      "C:\\\\vrclient"
   ],
   "version": 1
}
"""

def write_openvrpaths(prefix: Prefix) -> Path:
    target = prefix.drive_c / "users/steamuser/AppData/Local/openvr/openvrpaths.vrpath"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(OVP_TEMPLATE)
    return target

def _reg_set_section(text: str, header: str, section: list[str] | None) -> tuple[str, bool]:
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    hit = False
    while i < len(lines):
        if lines[i].startswith(header):
            j = i + 1
            while j < len(lines) and not lines[j].startswith("["):
                j += 1
            if section is not None:
                out.extend(section)
                out.append("")
            hit = True
            i = j
            continue
        out.append(lines[i])
        i += 1

    if not hit and section is not None:
        if out and out[-1].strip():
            out.append("")
        out.extend(section)
        out.append("")
    return "\n".join(out) + "\n", hit

def write_vr_registry(prefix: Prefix, runtime_root: str) -> Path:
    reg = prefix.user_reg
    header = f"[{VR_KEY}]"
    section = [
        f"{header} {int(time.time())}",
        f'"PROTON_VR_RUNTIME"="{runtime_root}"',
        '"state"=dword:00000001',
        f'"openvr_vulkan_instance_extensions"="{VR_EXTS}"',
    ]
    new_text, _ = _reg_set_section(
        reg.read_text(encoding="utf-8", errors="replace"), header, section)
    reg.write_text(new_text, encoding="utf-8")
    return reg

def remove_vr_config(prefix: Prefix) -> list[str]:
    log: list[str] = []
    ovp = prefix.drive_c / "users/steamuser/AppData/Local/openvr/openvrpaths.vrpath"
    if ovp.exists():
        ovp.unlink()
        log.append(f"已删除 {ovp}")
    else:
        log.append("openvrpaths.vrpath 本来就不存在")

    reg = prefix.user_reg
    header = f"[{VR_KEY}]"
    new_text, hit = _reg_set_section(
        reg.read_text(encoding="utf-8", errors="replace"), header, None)
    if hit:
        reg.write_text(new_text, encoding="utf-8")
        log.append("已从 user.reg 移除 Software\\Wine\\VR")
    else:
        log.append("注册表里本来就没有 Software\\Wine\\VR")
    return log

def apply_vr_config(prefix: Prefix, runtime_root: str) -> list[str]:
    log: list[str] = []
    ovp = write_openvrpaths(prefix)
    log.append(f"openvrpaths.vrpath → {ovp}")
    reg = write_vr_registry(prefix, runtime_root)
    log.append(f"Software\\Wine\\VR → {reg}")
    if pids_named("wineserver"):
        log.append("检测到 wineserver 正在运行：容器内程序退出时可能覆盖注册表")
    return log

ADW_CSS = """
.mono        { font-family: monospace; font-size: 0.85em; }
.status-ok   { color: #26a269; font-weight: 600; }
.status-bad  { color: #c01c28; font-weight: 600; }
.status-warn { color: #e5a50a; font-weight: 600; }
.status-off  { opacity: 0.5; }
.tiny        { font-size: 0.8em; }
"""

def icon(name: str, css: str | None = None) -> Gtk.Image:
    img = Gtk.Image.new_from_icon_name(name)
    if css:
        img.add_css_class(css)
    return img

STATUS_ICONS = {
    "ok": "object-select-symbolic",
    "idle": "media-playback-pause-symbolic",
    "warn": "dialog-warning-symbolic",
    "bad": "window-close-symbolic",
}
STATUS_CLASSES = {
    "ok": "status-ok",
    "idle": "status-off",
    "warn": "status-warn",
    "bad": "status-bad",
}

def set_status(icon_widget: Gtk.Image, level: str):
    icon_widget.set_from_icon_name(STATUS_ICONS.get(level, STATUS_ICONS["bad"]))
    for cls in ("status-ok", "status-off", "status-warn", "status-bad"):
        icon_widget.remove_css_class(cls)
    icon_widget.add_css_class(STATUS_CLASSES.get(level, "status-bad"))

class ProfileEditor(Adw.Window):

    def __init__(self, parent: Gtk.Window, profile: Profile | None = None):
        title = "编辑 VR Profile" if profile else "新建 VR Profile"
        super().__init__(transient_for=parent, modal=True, title=title,
                         default_width=560, default_height=680)
        self.result: Profile | None = None
        p = profile or Profile(
            name="新 profile",
            use_prime=bool(load_settings().get("prime_default", True)),
        )

        page = Adw.PreferencesPage()

        basic = Adw.PreferencesGroup(title="基本")
        page.add(basic)

        self.name_row = Adw.EntryRow(title="名称")
        self.name_row.set_text(p.name)
        basic.add(self.name_row)

        self.runtime_row = Adw.ComboRow(
            title="runtime",
            model=Gtk.StringList.new(["monado", "wivrn", "custom"]),
        )
        self.runtime_row.set_selected({"monado": 0, "wivrn": 1}.get(p.runtime, 2))
        basic.add(self.runtime_row)

        self.cmd_row = Adw.EntryRow(title="启动命令")
        self.cmd_row.set_text(p.command)
        basic.add(self.cmd_row)

        self.prime_row = None
        if have("prime-run"):
            self.prime_row = Adw.SwitchRow(title="使用 prime-run")
            self.prime_row.set_active(p.use_prime)
            basic.add(self.prime_row)

        self.args_row = Adw.EntryRow(title="附加参数")
        self.args_row.set_text(p.args)
        basic.add(self.args_row)

        env_group = Adw.PreferencesGroup(title="环境变量")
        add_btn = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER)
        add_btn.add_css_class("flat")
        add_btn.set_tooltip_text("添加一条")
        add_btn.connect("clicked", lambda *_: self._add_env_row())
        env_group.set_header_suffix(add_btn)
        page.add(env_group)
        self.env_group = env_group
        self.env_rows: list[Adw.EntryRow] = []
        for k, v in p.env.items():
            self._add_env_row(f"{k}={v}")
        if not self.env_rows:
            self._add_env_row("")

        hb = Adw.HeaderBar()
        hb.set_title_widget(Adw.WindowTitle(title=title))
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda *_: self.close())
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        save.connect("clicked", self._on_save)
        hb.pack_start(cancel)
        hb.pack_end(save)

        tv = Adw.ToolbarView()
        tv.add_top_bar(hb)
        tv.set_content(page)
        self.set_content(tv)

    def _add_env_row(self, text: str = ""):
        row = Adw.EntryRow(title="KEY=VALUE")
        row.set_text(text)
        del_btn = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER)
        del_btn.add_css_class("flat")
        del_btn.set_tooltip_text("删除")
        del_btn.connect("clicked", lambda *_: (
            self.env_group.remove(row),
            self.env_rows.remove(row) if row in self.env_rows else None,
        ))
        row.add_suffix(del_btn)
        self.env_group.add(row)
        self.env_rows.append(row)

    def _on_save(self, *_):
        env: dict[str, str] = {}
        for row in self.env_rows:
            line = row.get_text().strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
        runtimes = ["monado", "wivrn", "custom"]
        self.result = Profile(
            name=self.name_row.get_text().strip() or "未命名",
            runtime=runtimes[self.runtime_row.get_selected()],
            command=self.cmd_row.get_text().strip(),
            use_prime=self.prime_row.get_active() if self.prime_row is not None else False,
            env=env,
            args=self.args_row.get_text().strip(),
        )
        self.close()

class MachinePage(Adw.PreferencesPage):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.profiles = load_profiles()
        self.procs: dict[str, subprocess.Popen] = {}
        self.profile_rows: dict[str, dict] = {}
        self.gpu_rows: list[tuple[Gpu, Adw.ActionRow, Gtk.Label]] = []
        self.rt_rows: dict[str, tuple[Adw.ActionRow, Gtk.Image]] = {}
        self.rt_extra: dict[str, Gtk.Label] = {}

        self._build_gpu()
        self._build_profiles()
        self._build_runtime()
        self._sync_all()
        GLib.timeout_add_seconds(3, self._tick)

    def _build_gpu(self):
        self.gpu_group = Adw.PreferencesGroup(title="GPU")
        for g in discover_gpus():
            row = Adw.ActionRow(title=g.name)
            row.set_subtitle_lines(2)
            row.add_prefix(icon("video-display-symbolic"))
            badge = Gtk.Label()
            badge.add_css_class("tiny")
            row.add_suffix(badge)
            self.gpu_rows.append((g, row, badge))
            self.gpu_group.add(row)
        self.add(self.gpu_group)

    def _build_profiles(self):
        self.prof_group = Adw.PreferencesGroup(title="VR Profiles")
        add = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER)
        add.add_css_class("flat")
        add.set_tooltip_text("新建 profile")
        add.connect("clicked", self._on_new)
        self.prof_group.set_header_suffix(add)
        self.add(self.prof_group)

        group = Gio.SimpleActionGroup()
        for name, cb in (("edit", self._edit_by_name), ("delete", self._delete_by_name)):
            act = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            act.connect("activate", lambda a, p, cb=cb: cb(p.get_string()))
            group.add_action(act)
        self.insert_action_group("prof", group)

        for p in self.profiles:
            self._add_profile_row(p)

    def _add_profile_row(self, p: Profile):
        row = Adw.ActionRow(title=p.name, subtitle=self._profile_sub(p))
        row.set_subtitle_lines(2)
        row.add_prefix(icon("video-display-symbolic"))

        badge = Gtk.Label()
        badge.add_css_class("tiny")
        badge.add_css_class("status-off")
        row.add_suffix(badge)

        start = Gtk.Button(icon_name="media-playback-start-symbolic",
                           valign=Gtk.Align.CENTER)
        start.add_css_class("flat")
        start.set_tooltip_text("启动")
        start.connect("clicked", lambda *_: self._launch(p))
        row.add_suffix(start)

        stop = Gtk.Button(icon_name="media-playback-stop-symbolic",
                          valign=Gtk.Align.CENTER)
        stop.add_css_class("flat")
        stop.set_tooltip_text("停止")
        stop.connect("clicked", lambda *_: self._stop(p))
        row.add_suffix(stop)

        menu = Gio.Menu()
        menu.append("编辑", f"prof.edit::{p.name}")
        menu.append("删除", f"prof.delete::{p.name}")
        mb = Gtk.MenuButton(icon_name="view-more-symbolic", valign=Gtk.Align.CENTER,
                            menu_model=menu)
        mb.add_css_class("flat")
        mb.set_tooltip_text("更多")
        row.add_suffix(mb)

        row.set_activatable(True)
        row.connect("activated", lambda *_: self._edit_by_name(p.name))

        self.prof_group.add(row)
        self.profile_rows[p.name] = {"row": row, "badge": badge}

    @staticmethod
    def _profile_sub(p: Profile) -> str:
        argv = " ".join(profile_argv(p)) or p.command
        extras = ", ".join(f"{k}={v}" for k, v in p.env.items())
        return f"{p.runtime} · {argv}" + (f"\n{extras}" if extras else "")

    def _build_runtime(self):
        self.rt_group = Adw.PreferencesGroup(title="Runtime")
        entries = [
            ("monado", "monado-service"),
            ("wivrn", "wivrn-server"),
            ("socket", "IPC socket"),
            ("runtime", "OpenXR runtime"),
            ("xrizer", "xrizer"),
            ("protontricks", "protontricks"),
        ]
        for key, title in entries:
            row = Adw.ActionRow(title=title)
            img = icon("object-select-symbolic")
            row.add_suffix(img)
            extra = Gtk.Label()
            extra.add_css_class("tiny")
            extra.add_css_class("mono")
            row.add_suffix(extra)
            self.rt_group.add(row)
            self.rt_rows[key] = (row, img)
            self.rt_extra[key] = extra

        switch = Adw.ActionRow(title="切换 OpenXR runtime")
        for name in ("monado", "wivrn"):
            btn = Gtk.Button(label=name, valign=Gtk.Align.CENTER)
            btn.add_css_class("flat")
            btn.connect("clicked", lambda _b, n=name: self._switch_runtime(n))
            switch.add_suffix(btn)
        self.rt_group.add(switch)
        self.add(self.rt_group)

    def _sync_all(self):
        self._sync_gpu()
        self._sync_profiles()
        self._sync_runtime()

    def _sync_gpu(self):
        for g, row, badge in self.gpu_rows:
            power = read_text(Path("/sys/bus/pci/devices") / g.pci / "power/runtime_status") or g.power
            flags = []
            if g.boot_vga:
                flags.append("主显卡")
            if g.connected_outputs == 0:
                flags.append("无显示器")
            row.set_subtitle(
                f"{g.pci} · {g.driver} · {g.card}/{g.render_node or '?'} · "
                f"{g.vendor_id}/{g.device_id}" + (" · " + " · ".join(flags) if flags else "")
            )
            badge.set_text(power)
            badge.remove_css_class("status-ok")
            badge.remove_css_class("status-off")
            badge.add_css_class("status-off" if power == "suspended" else "status-ok")

    def _sync_profiles(self):
        rs = runtime_state()
        for p in self.profiles:
            info = self.profile_rows.get(p.name)
            if not info:
                continue
            running = self._is_running(p)
            badge = info["badge"]
            badge.set_text("运行中" if running else "已停止")
            badge.remove_css_class("status-ok")
            badge.remove_css_class("status-off")
            badge.add_css_class("status-ok" if running else "status-off")

    def _sync_runtime(self):
        rs = runtime_state()
        any_runtime = rs.monado_running or rs.wivrn_running
        state = {
            "monado": "ok" if rs.monado_running else ("idle" if rs.monado_installed else "bad"),
            "wivrn": "ok" if rs.wivrn_running else ("idle" if rs.wivrn_installed else "bad"),
            "socket": "ok" if rs.socket_present else ("bad" if any_runtime else "idle"),
            "runtime": "ok" if rs.active_runtime_ok else "bad",
            "xrizer": "ok" if rs.xrizer_ok else "bad",
            "protontricks": "ok" if rs.protontricks else "idle",
        }
        extras = {
            "monado": "运行中" if rs.monado_running else ("已安装" if rs.monado_installed else "未安装"),
            "wivrn": "运行中" if rs.wivrn_running else ("已安装" if rs.wivrn_installed else "未安装"),
            "socket": "" if rs.socket_present else "不存在",
            "runtime": f"{rs.active_runtime_name}",
            "xrizer": "已安装" if rs.xrizer_ok else "缺失",
            "protontricks": "可用" if rs.protontricks else "缺失",
        }
        for key, (row, img) in self.rt_rows.items():
            level = state[key]
            set_status(img, level)
            extra = self.rt_extra[key]
            extra.set_text(extras[key])
            for cls in ("status-ok", "status-off", "status-warn", "status-bad"):
                extra.remove_css_class(cls)
            extra.add_css_class(STATUS_CLASSES.get(level, "status-bad"))

    def _is_running(self, p: Profile) -> bool:
        proc = self.procs.get(p.name)
        if proc is not None and proc.poll() is None:
            return True
        names = {"monado": "monado-service", "wivrn": "wivrn-server"}.get(p.runtime)
        return bool(names and pids_named(names))

    def _on_new(self, *_):
        self._open_editor(None, None)

    def _edit_by_name(self, name: str):
        for i, p in enumerate(self.profiles):
            if p.name == name:
                self._open_editor(p, i)
                return

    def _open_editor(self, profile: Profile | None, index: int | None):
        dlg = ProfileEditor(self.win, profile)
        dlg._index = index

        def on_close(*_):
            if dlg.result is not None:
                if index is None:
                    self.profiles.append(dlg.result)
                else:
                    self.profiles[index] = dlg.result
                save_profiles(self.profiles)
                self._rebuild_profile_rows()
                self.win.toast("已保存 profile")
            return False

        dlg.connect("close-request", on_close)
        dlg.present()

    def _delete_by_name(self, name: str):
        for p in list(self.profiles):
            if p.name == name:
                self.profiles.remove(p)
                save_profiles(self.profiles)
                self._rebuild_profile_rows()
                self.win.toast(f"已删除 {name}")
                return

    def _rebuild_profile_rows(self):
        for info in self.profile_rows.values():
            self.prof_group.remove(info["row"])
        self.profile_rows.clear()
        for p in self.profiles:
            self._add_profile_row(p)
        self._sync_profiles()

    def _launch(self, p: Profile):
        if self._is_running(p):
            self.win.toast(f"{p.name} 已在运行")
            return
        if p.runtime == "wivrn" and pids_named("monado-service"):
            dlg = Adw.AlertDialog(
                heading="monado-service 正在运行",
                body="WiVRn 内嵌自己的 Monado，两者会抢同一个 IPC socket。先停掉 monado-service 吗？",
            )
            dlg.add_response("cancel", "取消")
            dlg.add_response("stop", "停掉并启动")
            dlg.set_response_appearance("stop", Adw.ResponseAppearance.SUGGESTED)
            dlg.choose(self.win, None, self._on_wivrn_answer, p)
            return
        self._launch_now(p)

    def _on_wivrn_answer(self, dlg, result, p: Profile):
        try:
            answer = dlg.choose_finish(result)
        except GLib.Error:
            return
        if answer != "stop":
            return
        for pid in pids_named("monado-service"):
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        GLib.timeout_add(900, lambda: (self._launch_now(p), False)[1])

    def _launch_now(self, p: Profile):
        argv = profile_argv(p)
        if not argv:
            self.win.toast("profile 没有启动命令")
            return
        env = os.environ.copy()
        env.update(p.env)
        log_dir = Path.home() / ".cache/vr-manager"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / (re.sub(r"[^\w.-]+", "_", p.name) + ".log")
        try:
            log_file = open(log_path, "wb")
            proc = subprocess.Popen(
                argv, env=env, start_new_session=True,
                stdin=subprocess.PIPE,
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
        except OSError as exc:
            self.win.toast(f"启动失败：{exc}")
            return
        self.procs[p.name] = proc
        self.win.toast(f"已启动 {p.name}（PID {proc.pid}）")
        GLib.timeout_add_seconds(3, self._check_started, p.name)
        GLib.timeout_add(800, self._tick)

    def _check_started(self, name: str):
        proc = self.procs.get(name)
        if proc is not None and proc.poll() not in (None, 0):
            self.win.toast(f"{name} 启动后立刻退出（rc={proc.returncode}），看 ~/.cache/vr-manager/")
        self._tick()
        return False

    def _stop(self, p: Profile):
        proc = self.procs.get(p.name)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            self.win.toast(f"已发送 SIGTERM：{p.name}")
        else:
            names = {"monado": "monado-service", "wivrn": "wivrn-server"}.get(p.runtime)
            if names:
                if not pids_named(names):
                    self.win.toast(f"{names} 没有在运行")
                    return
                for pid in pids_named(names):
                    try:
                        os.kill(pid, 15)
                    except OSError:
                        pass
                self.win.toast(f"已停止 {names}")
        GLib.timeout_add(600, self._tick)

    def _switch_runtime(self, name: str):
        script = HOME / ".local/bin/xr-runtime"
        if not script.exists():
            self.win.toast("没找到 ~/.local/bin/xr-runtime")
            return
        rc, out = run_capture([str(script), name], timeout=10)
        self.win.toast(out.strip() or f"rc={rc}")
        self._sync_runtime()

    def _tick(self):
        self._sync_all()
        return True

class BusyButton:

    def __init__(self, button: Gtk.Button, idle: str = "开始",
                 busy: str = "检查中…", done: str = "完毕"):
        self.button = button
        self.idle_text = idle
        self.busy_text = busy
        self.done_text = done
        self.seq = 0
        self.busy = False
        self._apply(idle, True)

    def start(self) -> int | None:
        if self.busy:
            return None
        self.busy = True
        self.seq += 1
        self._apply(self.busy_text, False)
        return self.seq

    def finish(self, seq: int):
        if seq != self.seq:
            return
        self._apply(self.done_text, False)
        GLib.timeout_add_seconds(3, self._restore, seq)

    def reset(self):
        self.seq += 1
        self.busy = False
        self._apply(self.idle_text, True)

    def _restore(self, seq: int):
        if seq == self.seq:
            self.busy = False
            self._apply(self.idle_text, True)
        return False

    def _apply(self, text: str, sensitive: bool):
        self.button.set_label(text)
        self.button.set_sensitive(sensitive)

class ProtonPage(Gtk.Box):
    def __init__(self, win: "MainWindow"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.prefixes: list[Prefix] = []
        self.current: Prefix | None = None
        self.rows: list[Adw.ActionRow] = []
        self.check_rows: list[Adw.ActionRow] = []
        self.detail_page: Adw.PreferencesPage | None = None

        self.split = Adw.OverlaySplitView()
        self.split.set_min_sidebar_width(280)
        self.split.set_max_sidebar_width(420)
        self.split.set_sidebar_width_fraction(0.34)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        side.set_margin_top(10)
        side.set_margin_bottom(10)
        side.set_margin_start(10)
        side.set_margin_end(6)

        head = Gtk.Box(spacing=6)
        title = Gtk.Label(label="容器", xalign=0, hexpand=True)
        title.add_css_class("heading")
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER)
        refresh.add_css_class("flat")
        refresh.set_tooltip_text("重新扫描 compatdata")
        refresh.connect("clicked", self._reload)
        head.append(title)
        head.append(refresh)
        side.append(head)

        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.add_css_class("navigation-sidebar")
        self.list.connect("row-selected", self._on_select)
        list_sc = Gtk.ScrolledWindow(child=self.list, vexpand=True)
        list_sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        list_sc.add_css_class("card")
        side.append(list_sc)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.empty = Adw.StatusPage(
            icon_name="view-list-symbolic",
            title="选择一个容器",
        )
        self.stack.add_named(self.empty, "empty")
        self.stack.set_visible_child_name("empty")

        self.split.set_sidebar(side)
        self.split.set_content(self.stack)
        self.append(self.split)

        self._reload()

    def _reload(self, *_):
        keep = self.current.appid if self.current else getattr(self.win, "select_appid", None)
        self.prefixes = discover_prefixes()
        while (row := self.list.get_row_at_index(0)) is not None:
            self.list.remove(row)
        self.rows.clear()
        for p in self.prefixes:
            row = Adw.ActionRow(title=p.name, subtitle=f"{p.appid} · {p.proton}")
            row.set_subtitle_lines(1)
            row.add_prefix(icon("folder-symbolic"))
            row.appid = p.appid
            if not p.has_container:
                row.set_subtitle(f"{p.appid} · 无容器")
            self.list.append(row)
            self.rows.append(row)

        want = str(keep) if keep else None
        if want:
            for i, p in enumerate(self.prefixes):
                if p.appid == want and i < len(self.rows):
                    self.list.select_row(self.rows[i])
                    break

    def _on_select(self, _lb, row):
        if row is None:
            return
        appid = getattr(row, "appid", None)
        for p in self.prefixes:
            if p.appid == appid:
                self.current = p
                if p.has_container:
                    self._render_detail()
                else:
                    self._render_missing()
                return

    def _render_missing(self):
        self.check_rows.clear()
        page = Adw.StatusPage(
            icon_name="dialog-warning-symbolic",
            title="没有找到 Wine 容器环境",
            description="· 程序不是通过 wine/proton 兼容层运行的\n"
                        "· 没有启动过程序来创建容器",
        )
        old = self.detail_page
        if old is not None:
            self.stack.remove(old)
        self.detail_page = page
        self.stack.add_named(page, "detail")
        self.stack.set_visible_child_name("detail")

    def _render_detail(self):
        p = self.current
        if p is None:
            return

        page = Adw.PreferencesPage()

        info = Adw.PreferencesGroup(title="容器")
        page.add(info)
        r1 = Adw.ActionRow(title=p.name, subtitle=f"appid {p.appid} · proton {p.proton}")
        r1.add_prefix(icon("applications-games-symbolic"))
        info.add(r1)
        r2 = Adw.ActionRow(title="Prefix 路径", subtitle=str(p.pfx))
        r2.set_subtitle_lines(2)
        open_btn = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER)
        open_btn.set_tooltip_text("打开目录")
        open_btn.connect("clicked", lambda *_: subprocess.Popen(
            ["xdg-open", str(p.pfx)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        r2.add_suffix(open_btn)
        info.add(r2)

        actions = Adw.PreferencesGroup(title="操作")
        page.add(actions)

        def action_row(title, button_label, cb, suggested=False):
            row = Adw.ActionRow(title=title)
            btn = Gtk.Button(label=button_label, valign=Gtk.Align.CENTER)
            if suggested:
                btn.add_css_class("suggested-action")
            btn.connect("clicked", cb)
            row.add_suffix(btn)
            actions.add(row)
            return row, btn

        _, apply_btn = action_row("应用标准 VR 配置", "写入", self._on_apply, suggested=True)
        self.apply_state = BusyButton(apply_btn, idle="写入", busy="写入中…")
        _, remove_btn = action_row("移除 VR 配置", "移除", self._on_remove)
        self.remove_state = BusyButton(remove_btn, idle="移除", busy="移除中…")
        self.deep_row, deep_btn = action_row("深度测试", "开始", self._on_deep)
        self.deep_state = BusyButton(deep_btn)

        self.checks_group = Adw.PreferencesGroup(title="检查项")
        page.add(self.checks_group)

        self.check_rows.clear()
        old = self.detail_page
        if old is not None:
            self.stack.remove(old)
        self.detail_page = page
        self.stack.add_named(page, "detail")
        self.stack.set_visible_child_name("detail")

        self._refresh_checks()

    def _render_checks(self, checks: list[Check]):
        group = self.checks_group
        for row in self.check_rows:
            group.remove(row)
        self.check_rows.clear()
        passed = sum(1 for c in checks if c.ok)
        group.set_title(f"检查项 · {passed}/{len(checks)} 通过")
        for c in checks:
            row = Adw.ActionRow(title=c.title)
            row.set_subtitle_lines(3)
            if c.detail:
                row.set_subtitle(c.detail)
            img = icon("object-select-symbolic")
            set_status(img, "ok" if c.ok else ("warn" if c.level == "warn" else "bad"))
            row.add_suffix(img)
            if not c.ok and c.fix:
                row.set_tooltip_text(c.fix)
            group.add(row)
            self.check_rows.append(row)

    def _refresh_checks(self):
        if self.current is None or not self.current.has_container:
            return
        self._render_checks(quick_checks(self.current))

    def _on_remove(self, *_):
        p = self.current
        if p is None or not p.has_container:
            return
        seq = self.remove_state.start()
        if seq is None:
            return
        log = remove_vr_config(p)
        self.remove_state.finish(seq)
        self._refresh_checks()
        self.win.toast("VR 配置已移除")
        dlg = Adw.AlertDialog(heading="移除结果", body="\n".join(log))
        dlg.add_response("ok", "好")
        dlg.choose(self.win, None, lambda *_: None)

    def _on_apply(self, *_):
        p = self.current
        if p is None or not p.has_container:
            return
        if not have("protontricks"):
            self.win.toast("没有 protontricks，无法写注册表")
            return
        seq = self.apply_state.start()
        if seq is None:
            return
        self.win.toast("正在写入 VR 配置…")

        def work():
            log = apply_vr_config(p, str(XRIZER_ROOT))
            GLib.idle_add(self._after_apply, log, seq)

        threading.Thread(target=work, daemon=True).start()

    def _after_apply(self, log: list[str], seq: int):
        self.apply_state.finish(seq)
        self._refresh_checks()
        self.win.toast("VR 配置已写入")
        dlg = Adw.AlertDialog(heading="配置结果", body="\n".join(log[:8]))
        dlg.add_response("ok", "好")
        dlg.choose(self.win, None, lambda *_: None)
        return False

    def _on_deep(self, *_):
        p = self.current
        if p is None or not p.has_container:
            return
        if not have("protontricks"):
            self.win.toast("没有 protontricks")
            return
        seq = self.deep_state.start()
        if seq is None:
            return
        self.win.toast("深度测试中（要起一次 wine）…")

        def work():
            chk = deep_check(p)
            GLib.idle_add(self._after_deep, chk, seq)

        threading.Thread(target=work, daemon=True).start()

    def _after_deep(self, chk: Check, seq: int):
        self.deep_state.finish(seq)
        dlg = Adw.AlertDialog(
            heading="深度测试通过" if chk.ok else "深度测试失败",
            body=chk.detail or chk.title,
        )
        dlg.add_response("ok", "好")
        dlg.choose(self.win, None, lambda *_: None)
        self.win.toast("深度测试完成" if chk.ok else "深度测试失败")
        return False

class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Gtk.Application, page: str = "machine",
                 select_appid: str | None = None, start_profile: str | None = None):
        super().__init__(application=app, title="VR Manager",
                         default_width=1000, default_height=760)
        self.select_appid = select_appid
        self.start_profile = start_profile

        self.view_stack = Adw.ViewStack()
        self.machine_page = MachinePage(self)
        self.proton_page = ProtonPage(self)
        self.view_stack.add_titled_with_icon(
            self.machine_page, "machine", "机器配置", "preferences-system-symbolic")
        self.view_stack.add_titled_with_icon(
            self.proton_page, "proton", "Win 程序", "applications-games-symbolic")

        switcher = Adw.ViewSwitcher(stack=self.view_stack,
                                    policy=Adw.ViewSwitcherPolicy.WIDE)
        hb = Adw.HeaderBar()
        hb.set_title_widget(switcher)

        menu = Gio.Menu()
        menu.append("首选项", "app.preferences")
        menu.append("关于 VR Manager", "app.about")
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu)
        menu_btn.set_tooltip_text("主菜单")
        hb.pack_end(menu_btn)

        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_child(self.view_stack)

        tv = Adw.ToolbarView()
        tv.add_top_bar(hb)
        tv.set_content(self.toast_overlay)
        self.set_content(tv)

        if page == "proton":
            GLib.idle_add(self._goto_proton)
        if start_profile:
            GLib.timeout_add(600, self._auto_start)

    def _goto_proton(self):
        self.view_stack.set_visible_child_name("proton")
        return False

    def _auto_start(self):
        for prof in self.machine_page.profiles:
            if prof.name == self.start_profile:
                self.machine_page._launch(prof)
                break
        return False

    def toast(self, text: str):
        self.toast_overlay.add_toast(Adw.Toast(title=text, timeout=4))

class VrManagerApp(Adw.Application):
    def __init__(self, page: str = "machine", select_appid: str | None = None,
                 start_profile: str | None = None):
        super().__init__(application_id=APP_ID, flags=0)
        self.page = page
        self.select_appid = select_appid
        self.start_profile = start_profile

    def _on_preferences(self, *_):
        win = self.props.active_window
        if win is None:
            return
        dlg = Adw.PreferencesDialog()
        dlg.set_title("首选项")
        page = Adw.PreferencesPage()
        dlg.add(page)

        settings = load_settings()

        general = Adw.PreferencesGroup(title="常规")
        page.add(general)
        prime_row = Adw.SwitchRow(title="新建 profile 默认启用 prime-run")
        prime_row.set_active(bool(settings.get("prime_default", True)))
        prime_row.connect("notify::active", self._on_prime_default)
        general.add(prime_row)

        rs = runtime_state()
        runtime_group = Adw.PreferencesGroup(title="OpenXR runtime")
        page.add(runtime_group)
        rt_row = Adw.ActionRow(
            title="当前 runtime",
            subtitle=f"{rs.active_runtime_name} → {rs.active_runtime_lib}",
        )
        for name in ("monado", "wivrn"):
            btn = Gtk.Button(label=name, valign=Gtk.Align.CENTER)
            btn.add_css_class("flat")
            btn.connect("clicked", lambda _b, n=name: win.machine_page._switch_runtime(n))
            rt_row.add_suffix(btn)
        runtime_group.add(rt_row)

        maint = Adw.PreferencesGroup(title="维护")
        page.add(maint)
        prof_row = Adw.ActionRow(title="Profile 配置", subtitle=str(PROFILES_JSON))
        reset = Gtk.Button(label="重置", valign=Gtk.Align.CENTER)
        reset.add_css_class("flat")
        reset.connect("clicked", self._reset_profiles)
        prof_row.add_suffix(reset)
        maint.add(prof_row)

        log_row = Adw.ActionRow(
            title="运行日志", subtitle=str(Path.home() / ".cache/vr-manager"))
        clear = Gtk.Button(label="清空", valign=Gtk.Align.CENTER)
        clear.add_css_class("flat")
        clear.connect("clicked", self._clear_logs)
        log_row.add_suffix(clear)
        maint.add(log_row)

        dlg.present(win)

    def _on_prime_default(self, row, _pspec):
        settings = load_settings()
        settings["prime_default"] = bool(row.get_active())
        save_settings(settings)

    def _reset_profiles(self, *_):
        save_profiles(Profile.defaults())
        win = self.props.active_window
        if win is not None:
            win.machine_page.profiles = load_profiles()
            win.machine_page._rebuild_profile_rows()
            win.toast("profile 已重置为默认")

    def _clear_logs(self, *_):
        count = 0
        for f in (Path.home() / ".cache/vr-manager").glob("*.log"):
            try:
                f.unlink()
                count += 1
            except OSError:
                pass
        win = self.props.active_window
        if win is not None:
            win.toast(f"已清空 {count} 个日志")

    def _on_about(self, *_):
        win = self.props.active_window
        dlg = Adw.AboutDialog(
            application_name="VR Manager",
            application_icon=app_icon_name(),
            developer_name="leleya-X",
            version=VERSION,
            comments="管理 OpenXR runtime（Monado/WiVRn）与 Proton 容器的 VR 配置",
            website="https://github.com/leleya-X/vr-manager",
            issue_url="https://github.com/leleya-X/vr-manager/issues",
            developers=["leleya-X"],
        )
        dlg.present(win)

    def do_startup(self):
        Adw.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_data(ADW_CSS.encode())
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        for name, cb in (("preferences", self._on_preferences), ("about", self._on_about)):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
        self.set_accels_for_action("app.preferences", ["<Control>comma"])
        self.set_accels_for_action("app.about", ["F1"])

    def do_activate(self):
        win = self.props.active_window or MainWindow(
            self, page=self.page, select_appid=self.select_appid,
            start_profile=self.start_profile)
        win.present()

def selftest() -> int:
    print("== GPU ==")
    for g in discover_gpus():
        print(f"  {g.pci}  {g.name}")
        print(f"    driver={g.driver} card={g.card} render={g.render_node} "
              f"power={g.power} boot_vga={g.boot_vga} outputs={g.connected_outputs}")
    print("\n== Runtime ==")
    rs = runtime_state()
    for k, v in rs.__dict__.items():
        print(f"  {k:24s} {v}")
    print("\n== Profiles ==")
    for p in load_profiles():
        print(f"  {p.name} [{p.runtime}] -> {' '.join(profile_argv(p))}")
    print("\n== Containers ==")
    prefixes = discover_prefixes()
    for p in prefixes:
        print(f"  {p.appid}  {p.name}  ({p.proton})")
    print("\n== Checks（对每个容器）==")
    for p in prefixes:
        if not p.has_container:
            print(f"  {p.appid} {p.name}: 无容器")
            continue
        checks = quick_checks(p, rs)
        bad = [c for c in checks if not c.ok]
        print(f"  {p.appid} {p.name}: {len(checks) - len(bad)}/{len(checks)} ok")
        for c in bad:
            print(f"      ✘ {c.title} — {c.detail}")
    return 0

def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    page = "machine"
    select: str | None = None
    start_profile: str | None = None
    clean: list[str] = []
    skip_next = False
    for i, arg in enumerate(argv):
        if skip_next:
            skip_next = False
            continue
        if arg == "--page" and i + 1 < len(argv):
            page = argv[i + 1]
            skip_next = True
            continue
        if arg.startswith("--page="):
            page = arg.split("=", 1)[1]
            continue
        if arg == "--select" and i + 1 < len(argv):
            select = argv[i + 1]
            skip_next = True
            continue
        if arg.startswith("--select="):
            select = arg.split("=", 1)[1]
            continue
        if arg == "--start-profile" and i + 1 < len(argv):
            start_profile = argv[i + 1]
            skip_next = True
            continue
        if arg.startswith("--start-profile="):
            start_profile = arg.split("=", 1)[1]
            continue
        clean.append(arg)
    app = VrManagerApp(page=page, select_appid=select, start_profile=start_profile)
    return app.run(clean)

if __name__ == "__main__":
    sys.exit(main(sys.argv))
