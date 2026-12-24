"""Tests for gpu.py (`ccrew gpu`): the GPU decision for browser end-to-end runs.

Run from the repository root: python3 -m unittest discover -s install -p 'test_gpu.py'

No real browser is started. Detection reads a fake machine (FakeSystem); the probe is a scripted runner; the Node half
(gpu_probe.mjs) runs against a fake `playwright-core` package whose `chromium.launch` is a stub, so the real script is
exercised (arguments, environment, closing the browser) without Chromium. Those tests skip when node is missing.
Python 3.8+, standard library only. Scratch folders live in .cache/test-gpu and are removed by each test.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

GUARD_DIR = Path(__file__).resolve().parent / "guard"
INSTALL_DIR = Path(__file__).resolve().parent
SCRATCH = Path(__file__).resolve().parent.parent / ".cache" / "test-gpu"
NODE = shutil.which("node")


def load(name: str, path: Path, register: bool = False):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    if register:
        sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(GUARD_DIR))
gpu = load("gpu", GUARD_DIR / "gpu.py", register=True)
crew_guard = load("crew_guard_gpu_test", GUARD_DIR / "crew_guard.py")

NVIDIA_VK = "ANGLE (NVIDIA, Vulkan 1.4.329 (NVIDIA NVIDIA GeForce RTX 4060 Ti (0x00002803)), NVIDIA)"
NVIDIA_GL = "ANGLE (NVIDIA Corporation, NVIDIA GeForce RTX 4060 Ti/PCIe/SSE2, OpenGL ES 3.2)"
INTEL_UHD = "ANGLE (Intel, Mesa Intel(R) UHD Graphics 620 (KBL GT2), OpenGL 4.6)"
SWIFT = "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero) (0x0000C0DE)), SwiftShader driver)"


# --------------------------------------------------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------------------------------------------------

class FakeSystem(gpu.System):
    """A machine described by data: files, devices, folders, links, tools on PATH, and tool output."""

    def __init__(self, os_name="linux", machine="x86_64", files=None, nodes=(), dirs=None, links=None, tools=(),
                 outputs=None, env=None, release="6.8.0-test", euid=1000, mac="14.5"):
        super().__init__(env={} if env is None else env)
        self._os, self._machine, self._release, self._euid, self._mac = os_name, machine, release, euid, mac
        self.files, self.nodes, self.dirs, self.links = dict(files or {}), set(nodes), dict(dirs or {}), dict(links or {})
        self.tools, self.outputs, self.calls = set(tools), dict(outputs or {}), []

    def os_name(self):
        return self._os

    def machine(self):
        return self._machine

    def release(self):
        return self._release

    def mac_version(self):
        return self._mac

    def euid(self):
        return self._euid

    def exists(self, path):
        return path in self.files or path in self.nodes or path in self.dirs

    def read(self, path, limit=65536):
        text = self.files.get(path)
        return None if text is None else text[:limit]

    def listdir(self, path):
        return list(self.dirs.get(path, []))

    def link_name(self, path):
        return self.links.get(path)

    def which(self, name):
        return f"/usr/bin/{name}" if name in self.tools else None

    def run(self, argv, timeout=gpu.TOOL_TIMEOUT_S):
        self.calls.append(list(argv))
        return self.outputs.get(argv[0])


def linux_box(cards=(("0x10de", "0x2803", "nvidia"),), extra_dirs=(), **kwargs):
    """A Linux machine with one DRM card per (vendor, device, driver); a driver of None is a SoC card with no PCI ids."""
    files, links, names = {}, {}, []
    for index, (vendor, device, driver) in enumerate(cards):
        base = f"/sys/class/drm/card{index}/device"
        names.append(f"card{index}")
        names.append(f"card{index}-DP-1")  # a connector entry is never a card
        links[f"{base}/driver"] = driver
        if vendor:
            files[f"{base}/vendor"], files[f"{base}/device"] = vendor + "\n", device + "\n"
    dirs = {"/sys/class/drm": names + list(extra_dirs)}
    dirs.update(kwargs.pop("dirs", {}))
    files.update(kwargs.pop("files", {}))
    return FakeSystem(files=files, dirs=dirs, links=links, **kwargs)


def hit(renderer, browser="159.0.8154.6"):
    return {"renderer": renderer, "vendor": "Google Inc.", "api": "webgl2", "browser": browser}


class Scripted:
    """A runner factory whose probe answers come from a table keyed by candidate name; every call is recorded."""

    def __init__(self, answers=None, default=None):
        self.answers = dict(answers or {})
        self.default = hit(SWIFT) if default is None else default
        self.calls = []
        self.timeouts = []

    def factory(self, pw, env):
        def run(cand, timeout=gpu.PROBE_TIMEOUT_S):
            self.calls.append(cand.name)
            self.timeouts.append(timeout)
            value = self.answers.get(cand.name, self.default)
            if isinstance(value, Exception):
                raise value
            return value(cand) if callable(value) else value
        return run


def found_playwright(version="1.65.2"):
    return lambda node, cwd, explicit, env: (gpu.Playwright("/pw", "/pw", version), "")


BROWSERS_JSON = json.dumps({"browsers": [
    {"name": "chromium", "revision": "1255", "browserVersion": "159.0.8154.6"},
    {"name": "chromium-headless-shell", "revision": "1255", "browserVersion": "159.0.8154.6"}]})


# --------------------------------------------------------------------------------------------------------------------
# Renderer string -> decision
# --------------------------------------------------------------------------------------------------------------------

class ClassifyRendererTests(unittest.TestCase):
    HARDWARE = [
        # (renderer, vendor, kind)
        (NVIDIA_VK, "nvidia", "discrete"),
        (NVIDIA_GL, "nvidia", "discrete"),
        ("ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)", "nvidia", "discrete"),
        ("ANGLE (NVIDIA Corporation, NVIDIA Tegra Orin (nvgpu)/integrated, OpenGL ES 3.2)", "nvidia", "integrated"),
        ("ANGLE (AMD, Vulkan 1.3.255 (AMD Radeon RX 6800 XT (RADV NAVI21)), radv-23.2.1)", "amd", "discrete"),
        ("ANGLE (AMD, AMD Radeon Graphics (radeonsi, gfx1103_r1, LLVM 17.0.6, DRM 3.57), OpenGL 4.6)", "amd", "integrated"),
        ("ANGLE (AMD, AMD Radeon 780M Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)", "amd", "integrated"),
        ("ANGLE (AMD, AMD Radeon Pro W7800 (radeonsi, navi31), OpenGL 4.6)", "amd", "discrete"),
        ("ANGLE (AMD, Radeon Vega 8 Graphics, OpenGL 4.6)", "amd", "integrated"),
        (INTEL_UHD, "intel", "integrated"),
        ("ANGLE (Intel, Vulkan 1.3.255 (Intel(R) Iris(R) Xe Graphics (ADL GT2)), Intel open-source Mesa driver)", "intel", "integrated"),
        ("ANGLE (Intel, Mesa Intel(R) Arc(tm) A770 Graphics (DG2), OpenGL 4.6)", "intel", "discrete"),
        ("ANGLE (Intel, Mesa Intel(R) Arc(tm) B580 Graphics (BMG G21), OpenGL 4.6)", "intel", "discrete"),
        ("ANGLE (Intel, Mesa Intel(R) Arc(tm) Graphics (MTL), OpenGL 4.6)", "intel", "integrated"),
        ("ANGLE (Apple, ANGLE Metal Renderer: Apple M2 Pro, Unspecified Version)", "apple", "integrated"),
        ("ANGLE (ARM, Mali-G78, OpenGL ES 3.2)", "arm", "integrated"),
        ("ANGLE (ARM, Vulkan 1.3.0 (Mali-G610 MC4 (Panfrost)), Mesa 24.0)", "arm", "integrated"),
        ("ANGLE (Qualcomm, Adreno (TM) 740, OpenGL ES 3.2)", "qualcomm", "integrated"),
        ("ANGLE (Qualcomm, Vulkan 1.3.0 (Turnip Adreno (TM) 740), Mesa 24.0)", "qualcomm", "integrated"),
        ("ANGLE (Imagination Technologies, PowerVR B-Series BXE-4-32, OpenGL ES 3.2)", "imagination", "integrated"),
        ("ANGLE (Broadcom, V3D 7.1.7, OpenGL ES 3.1)", "broadcom", "integrated"),
        ("ANGLE (Microsoft Corporation, D3D12 (NVIDIA GeForce RTX 3080 Ti), OpenGL 4.6 (Core Profile) Mesa 24.0)", "nvidia", "discrete"),
        ("ANGLE (Moore Threads, MTT S80, OpenGL ES 3.2)", "other", "unknown"),  # a vendor nobody listed is still hardware
        ("ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Ti™ – テスト, OpenGL ES 3.2)", "nvidia", "discrete"),  # Unicode
        ("GPU", "other", "unknown"),  # three letters: the shortest accepted string
    ]
    SOFTWARE = [
        SWIFT,
        "Google SwiftShader",
        "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)), SwiftShader driver-5.0.0)",
        "llvmpipe (LLVM 15.0.7, 256 bits)",
        "ANGLE (Mesa, llvmpipe (LLVM 17.0.6, 256 bits), OpenGL 4.5)",
        "softpipe",
        "Gallium 0.4 on softpipe",
        "ANGLE (Mesa, Vulkan 1.3.255 (llvmpipe (LLVM 15.0.7, 256 bits) (0x0000C0DE)), lavapipe)",
        "lavapipe",
        "ANGLE (Microsoft, Microsoft Basic Render Driver Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "Microsoft Basic Render Driver",
        "ANGLE (Microsoft Corporation, D3D12 (Microsoft Basic Render Driver), OpenGL 4.6)",
        "Apple Software Renderer",
        "Software",
        "Mesa Software Rasterizer",
        "SWIFTSHADER",                      # case does not matter
        "NVIDIA (llvmpipe fallback)",        # a vendor name does not outvote a software marker
    ]
    UNUSABLE = [None, "", "   ", "\n\t", 0, 123, ["NVIDIA"], {}, b"NVIDIA", "??", "ab", "12345", "null", "undefined", "NONE",
                "Unknown", "n/a", "NaN", "WebGL unavailable", "\x00\x00\x00", "----", "☃☃☃"]

    def test_hardware_strings_are_accepted_with_vendor_and_kind(self):
        for renderer, vendor, kind in self.HARDWARE:
            with self.subTest(renderer=renderer):
                verdict = gpu.classify_renderer(renderer)
                self.assertEqual(verdict.decision, "hardware")
                self.assertEqual((verdict.vendor, verdict.kind), (vendor, kind))

    def test_software_strings_are_rejected(self):
        for renderer in self.SOFTWARE:
            with self.subTest(renderer=renderer):
                self.assertEqual(gpu.classify_renderer(renderer).decision, "software")

    def test_empty_missing_and_garbage_are_unusable_never_accepted(self):
        for renderer in self.UNUSABLE:
            with self.subTest(renderer=renderer):
                self.assertEqual(gpu.classify_renderer(renderer).decision, "unusable")

    def test_surrounding_whitespace_is_ignored(self):
        self.assertEqual(gpu.classify_renderer("  " + NVIDIA_VK + "\n").decision, "hardware")
        self.assertEqual(gpu.classify_renderer("\t" + SWIFT + " ").decision, "software")

    def test_the_decision_is_never_hardware_for_a_string_naming_a_software_rasteriser(self):
        for marker in ("swiftshader", "llvmpipe", "softpipe", "lavapipe", "Microsoft Basic Render", "Software"):
            with self.subTest(marker=marker):
                self.assertEqual(gpu.classify_renderer(f"ANGLE (NVIDIA, NVIDIA GeForce RTX 4090 via {marker})").decision, "software")

    def test_a_huge_string_is_classified_and_the_reason_stays_short(self):
        verdict = gpu.classify_renderer("x" * 10_000 + "!")
        self.assertEqual(verdict.decision, "hardware")
        self.assertLess(len(verdict.reason), 200)
        self.assertLessEqual(len(gpu.clean("x" * 10_000)), 200)

    def test_clean_replaces_control_characters(self):
        self.assertEqual(gpu.clean("a\x1b[31mb\nc"), "a?[31mb?c")


# --------------------------------------------------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------------------------------------------------

class DetectionTests(unittest.TestCase):
    def test_arch_names_are_normalised(self):
        for raw, expected in (("x86_64", "x86_64"), ("AMD64", "x86_64"), ("x64", "x86_64"), ("arm64", "arm64"),
                              ("aarch64", "arm64"), ("ARM64", "arm64"), ("riscv64", "riscv64"), ("", "unknown")):
            with self.subTest(raw=raw):
                self.assertEqual(gpu.normalise_arch(raw), expected)

    def test_linux_nvidia_proprietary_reads_ids_driver_and_version(self):
        system = linux_box(files={"/proc/driver/nvidia/version":
                                  "NVRM version: NVIDIA UNIX x86_64 Kernel Module  595.112.07  Fri Dec  5 2026\n"},
                           nodes=("/dev/nvidiactl",), dirs={"/dev/dri": ["card0", "renderD128"]})
        host = gpu.detect_host(system)
        self.assertEqual((host.os, host.arch), ("linux", "x86_64"))
        self.assertEqual(host.gpus, (gpu.Gpu("10de", "2803", "nvidia"),))
        self.assertEqual(host.driver_version, "595.112.07")
        self.assertTrue(host.dri_render and host.nvidia_dev)
        self.assertFalse(host.hybrid or host.container or host.wsl)

    def test_nvidia_open_kernel_module_version_line_is_read_too(self):
        text = "NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  570.133.07  Release Build\n"
        self.assertEqual(gpu.nvidia_driver_version(FakeSystem(files={"/proc/driver/nvidia/version": text})), "570.133.07")

    def test_nvidia_version_falls_back_to_nvidia_smi(self):
        system = FakeSystem(tools=("nvidia-smi",), outputs={"nvidia-smi": "595.112.07\n"})
        self.assertEqual(gpu.nvidia_driver_version(system), "595.112.07")
        bad = FakeSystem(tools=("nvidia-smi",), outputs={"nvidia-smi": "Failed to initialize NVML\n"})
        self.assertEqual(gpu.nvidia_driver_version(bad), "")

    def test_linux_arm64_soc_gpu_without_pci_ids(self):
        host = gpu.detect_host(linux_box(cards=((None, None, "panfrost"),), machine="aarch64"))
        self.assertEqual(host.arch, "arm64")
        self.assertEqual(host.gpus, (gpu.Gpu("soc", "panfrost", "panfrost"),))
        self.assertEqual(host.driver_version, "kernel 6.8.0-test")

    def test_mesa_amd_and_intel_use_the_kernel_release_as_driver_version(self):
        host = gpu.detect_host(linux_box(cards=(("0x1002", "0x73bf", "amdgpu"),)))
        self.assertEqual(host.gpus, (gpu.Gpu("1002", "73bf", "amdgpu"),))
        self.assertEqual(host.driver_version, "kernel 6.8.0-test")

    def test_two_gpus_are_hybrid(self):
        host = gpu.detect_host(linux_box(cards=(("0x8086", "0x3e9b", "i915"), ("0x10de", "0x2520", "nvidia"))))
        self.assertTrue(host.hybrid)
        self.assertEqual(len(host.gpus), 2)

    def test_display_only_and_fake_cards_are_not_gpus(self):
        host = gpu.detect_host(linux_box(cards=((None, None, "simpledrm"), ("0x1234", "0x1111", "vkms"))))
        self.assertEqual(host.gpus, ())

    def test_server_and_vm_display_drivers_are_not_gpus(self):
        for driver in ("ast", "mgag200", "bochs", "bochs-drm", "cirrus", "cirrus-qemu", "hyperv_drm", "qxl", "simpledrm", "vkms"):
            with self.subTest(driver=driver):
                host = gpu.detect_host(linux_box(cards=(("0x1234", "0x1111", driver),)))
                self.assertEqual(host.gpus, ())

    def test_vmwgfx_and_virtio_gpu_can_offer_3d_so_they_stay_gpus(self):
        for driver in ("vmwgfx", "virtio_gpu"):
            with self.subTest(driver=driver):
                host = gpu.detect_host(linux_box(cards=(("0x15ad", "0x0405", driver),)))
                self.assertEqual(len(host.gpus), 1)

    def test_a_display_only_vm_with_a_render_node_is_not_probed(self):
        host = gpu.detect_host(linux_box(cards=(("0x1b36", "0x0100", "qxl"),), dirs={"/dev/dri": ["card0", "renderD128"]}))
        ok, why = gpu.gpu_reachable(host)
        self.assertFalse(ok)
        self.assertIn("no GPU found", why)

    def test_a_card_with_no_driver_bound_is_ignored(self):
        host = gpu.detect_host(linux_box(cards=(("0x10de", "0x2803", ""),)))
        self.assertEqual(host.gpus, ())

    def test_malformed_pci_ids_never_become_launch_environment(self):
        host = gpu.detect_host(linux_box(cards=(("0xZZ;rm", "0x2803", "weird"),)))
        self.assertEqual(host.gpus, (gpu.Gpu("soc", "weird", "weird"),))

    def test_nvidia_driver_without_a_drm_card_is_still_a_gpu(self):
        system = FakeSystem(files={"/proc/driver/nvidia/version": "NVRM version: NVIDIA UNIX x86_64 Kernel Module  550.54.14  x\n"},
                            nodes=("/dev/nvidiactl",))
        host = gpu.detect_host(system)
        self.assertEqual(host.gpus, (gpu.Gpu("10de", "", "nvidia"),))
        self.assertEqual(host.driver_version, "550.54.14")

    def test_duplicate_cards_count_once(self):
        host = gpu.detect_host(linux_box(cards=(("0x10de", "0x2803", "nvidia"), ("0x10de", "0x2803", "nvidia"))))
        self.assertEqual(len(host.gpus), 1)
        self.assertFalse(host.hybrid)

    def test_wsl2_is_recognised_by_kernel_release_and_dxg(self):
        host = gpu.detect_host(FakeSystem(files={"/proc/sys/kernel/osrelease": "5.15.167.4-microsoft-standard-WSL2\n"},
                                          nodes=("/dev/dxg",)))
        self.assertTrue(host.wsl and host.dxg)
        self.assertEqual(gpu.gpu_reachable(host), (True, ""))

    def test_wsl_by_environment_variable(self):
        self.assertTrue(gpu.detect_host(FakeSystem(env={"WSL_DISTRO_NAME": "Ubuntu"})).wsl)

    def test_wsl_without_dxg_has_no_gpu(self):
        host = gpu.detect_host(FakeSystem(files={"/proc/sys/kernel/osrelease": "4.4.0-19041-Microsoft\n"}))
        ok, why = gpu.gpu_reachable(host)
        self.assertFalse(ok)
        self.assertIn("/dev/dxg", why)

    def test_container_markers(self):
        for kwargs in ({"nodes": ("/.dockerenv",)}, {"nodes": ("/run/.containerenv",)}, {"env": {"container": "podman"}},
                       {"nodes": ("/run/host/container-manager",)}):
            with self.subTest(kwargs=kwargs):
                self.assertTrue(gpu.detect_host(FakeSystem(**kwargs)).container)
        self.assertFalse(gpu.detect_host(FakeSystem()).container)

    def test_container_without_passthrough_is_software_with_the_fix_named(self):
        host = gpu.detect_host(linux_box(nodes=("/.dockerenv",)))  # the host's sysfs is visible, its devices are not
        ok, why = gpu.gpu_reachable(host)
        self.assertFalse(ok)
        self.assertIn("--device /dev/dri", why)
        self.assertIn("--gpus all", why)
        self.assertIn("graphics", why)

    def test_container_with_a_dri_render_node_is_reachable(self):
        host = gpu.detect_host(linux_box(cards=(("0x8086", "0x9a49", "i915"),), nodes=("/.dockerenv",),
                                         dirs={"/dev/dri": ["renderD128"]}))
        self.assertEqual(gpu.gpu_reachable(host), (True, ""))

    def test_container_with_nvidia_devices_is_reachable_and_hints_at_capabilities(self):
        base = dict(nodes=("/.dockerenv", "/dev/nvidiactl"))
        for caps, hinted in (("compute,utility", True), ("", True), ("graphics,utility", False), ("all", False),
                             ("display", False), (" graphics , compute", False)):
            with self.subTest(caps=caps):
                host = gpu.detect_host(linux_box(env={"NVIDIA_DRIVER_CAPABILITIES": caps} if caps else {}, **base))
                self.assertEqual(gpu.gpu_reachable(host), (True, ""))
                self.assertEqual(bool(gpu.container_hint(host)), hinted)
        host = gpu.detect_host(linux_box(env={"NVIDIA_DRIVER_CAPABILITIES": "compute,utility"}, **base))
        self.assertIn("graphics capability", gpu.container_hint(host))

    def test_no_container_hint_outside_containers(self):
        self.assertEqual(gpu.container_hint(gpu.detect_host(linux_box(nodes=("/dev/nvidiactl",)))), "")

    def test_native_linux_with_no_gpu_at_all(self):
        ok, why = gpu.gpu_reachable(gpu.detect_host(FakeSystem()))
        self.assertFalse(ok)
        self.assertIn("no GPU found", why)

    def test_macos_apple_silicon_from_system_profiler(self):
        sample = json.dumps({"SPDisplaysDataType": [{"_name": "Apple M2 Pro", "sppci_model": "Apple M2 Pro",
                                                     "spdisplays_vendor": "sppci_vendor_Apple", "sppci_cores": "19"}]})
        host = gpu.detect_host(FakeSystem(os_name="darwin", machine="arm64", tools=("system_profiler",),
                                          outputs={"system_profiler": sample}))
        self.assertEqual((host.os, host.arch), ("darwin", "arm64"))
        self.assertEqual(host.gpus, (gpu.Gpu("sppci_vendor_apple", "Apple M2 Pro", "metal"),))
        self.assertEqual(host.driver_version, "macOS 14.5")
        self.assertEqual(gpu.gpu_reachable(host), (True, ""))

    def test_macos_two_gpus_are_hybrid(self):
        sample = json.dumps({"SPDisplaysDataType": [{"sppci_model": "Intel UHD Graphics 630"},
                                                    {"sppci_model": "AMD Radeon Pro 5500M"}]})
        host = gpu.detect_host(FakeSystem(os_name="darwin", outputs={"system_profiler": sample}))
        self.assertTrue(host.hybrid)

    def test_system_profiler_garbage_yields_no_gpus_not_an_error(self):
        for text in (None, "", "not json", "[]", '{"SPDisplaysDataType": "x"}', '{"SPDisplaysDataType": [1, null, {}]}'):
            with self.subTest(text=text):
                self.assertEqual(gpu.parse_system_profiler(text), [])

    def test_windows_gpus_from_powershell_list_and_single_object(self):
        row = {"Name": "NVIDIA GeForce RTX 3060", "DriverVersion": "31.0.15.5222",
               "PNPDeviceID": "PCI\\VEN_10DE&DEV_2504&SUBSYS_1"}
        for payload in ([row], row):
            with self.subTest(kind=type(payload).__name__):
                host = gpu.detect_host(FakeSystem(os_name="windows", machine="AMD64", outputs={"powershell": json.dumps(payload)}))
                self.assertEqual((host.os, host.arch), ("windows", "x86_64"))
                self.assertEqual(host.gpus, (gpu.Gpu("10de", "2504", "d3d11"),))
                self.assertEqual(host.driver_version, "31.0.15.5222")

    def test_windows_virtual_adapters_are_not_gpus(self):
        rows = [{"Name": "Microsoft Basic Display Adapter", "PNPDeviceID": "ROOT\\BASICDISPLAY"},
                {"Name": "Microsoft Remote Display Adapter"}]
        self.assertEqual(gpu.parse_win32_video(json.dumps(rows)), ([], ""))
        self.assertEqual(gpu.parse_win32_video("garbage"), ([], ""))
        self.assertEqual(gpu.parse_win32_video(None), ([], ""))

    def test_windows_and_macos_are_always_reachable_for_the_gate(self):
        for os_name in ("windows", "darwin"):
            self.assertEqual(gpu.gpu_reachable(gpu.detect_host(FakeSystem(os_name=os_name))), (True, ""))


# --------------------------------------------------------------------------------------------------------------------
# Candidates
# --------------------------------------------------------------------------------------------------------------------

def host_of(**kwargs):
    base = dict(os="linux", arch="x86_64", gpus=(gpu.Gpu("10de", "2803", "nvidia"),), driver_version="595.112.07",
                container=False, wsl=False, dri_render=True, nvidia_dev=True, dxg=False, nvidia_caps="")
    base.update(kwargs)
    return gpu.Host(**base)


class CandidateTests(unittest.TestCase):
    def names(self, host, channel=None):
        return [c.name for c in gpu.build_candidates(host, channel)]

    def test_linux_single_gpu_order_is_vulkan_then_gl_egl_then_blocklist_override(self):
        cands = gpu.build_candidates(host_of())
        self.assertEqual([c.name for c in cands], ["vulkan", "gl-egl", "vulkan, blocklist override", "gl-egl, blocklist override"])
        self.assertEqual(cands[0].args, ["--use-angle=vulkan", "--enable-gpu-rasterization"])
        self.assertEqual(cands[1].args, ["--use-angle=gl-egl", "--enable-gpu-rasterization"])
        self.assertEqual(cands[2].args, ["--use-angle=vulkan", "--enable-gpu-rasterization", "--ignore-gpu-blocklist"])
        self.assertTrue(all(c.channel is None and c.env == {} and c.want == "any" for c in cands))

    def test_x86_64_and_arm64_get_the_same_candidates(self):
        self.assertEqual(self.names(host_of(arch="x86_64")), self.names(host_of(arch="arm64")))

    def test_no_candidate_ever_passes_enable_features(self):
        hosts = (host_of(), host_of(wsl=True), host_of(gpus=(gpu.Gpu("10de", "2520", "nvidia"), gpu.Gpu("8086", "3e9b", "i915"))),
                 host_of(os="darwin"), host_of(os="windows"), host_of(os="darwin", gpus=(gpu.Gpu("a", "b", "metal"), gpu.Gpu("c", "d", "metal"))))
        for host in hosts:
            for cand in gpu.build_candidates(host):
                with self.subTest(host=host.os, cand=cand.name):
                    self.assertFalse(any(a.startswith("--enable-features") for a in cand.args))
                    self.assertTrue(all(isinstance(a, str) for a in cand.args))
                    self.assertTrue(all(isinstance(k, str) and isinstance(v, str) for k, v in cand.env.items()))

    def test_the_channel_given_by_the_caller_is_used_everywhere(self):
        for cand in gpu.build_candidates(host_of(), "chrome"):
            self.assertEqual(cand.channel, "chrome")

    def test_nvidia_intel_hybrid_tries_the_nvidia_offload_first_and_only_accepts_discrete(self):
        host = host_of(gpus=(gpu.Gpu("8086", "3e9b", "i915"), gpu.Gpu("10de", "2520", "nvidia")))
        cands = gpu.build_candidates(host)
        self.assertEqual(cands[0].name, "vulkan, select 10de:2520")
        self.assertEqual(cands[0].env, {"__NV_PRIME_RENDER_OFFLOAD": "1", "__VK_LAYER_NV_optimus": "NVIDIA_only",
                                        "__GLX_VENDOR_LIBRARY_NAME": "nvidia"})
        self.assertEqual(cands[1].name, "vulkan, select 8086:3e9b")
        self.assertEqual(cands[1].env, {"DRI_PRIME": "8086:3e9b", "MESA_VK_DEVICE_SELECT": "8086:3e9b"})
        self.assertEqual([c.want for c in cands[:4]], ["discrete"] * 4)
        names = [c.name for c in cands]
        self.assertEqual(names[2:4], ["gl-egl, select 10de:2520", "gl-egl, select 8086:3e9b"])
        self.assertEqual(names[4:6], ["vulkan", "gl-egl"])  # then the platform default, any GPU
        self.assertEqual(names[6:], ["vulkan, blocklist override", "gl-egl, blocklist override"])

    def test_mesa_hybrid_selects_each_gpu_by_vendor_and_device_id(self):
        host = host_of(gpus=(gpu.Gpu("1002", "73bf", "amdgpu"), gpu.Gpu("8086", "9a49", "i915")), nvidia_dev=False)
        envs = [c.env for c in gpu.build_candidates(host) if c.want == "discrete"]
        self.assertIn({"DRI_PRIME": "1002:73bf", "MESA_VK_DEVICE_SELECT": "1002:73bf"}, envs)
        self.assertIn({"DRI_PRIME": "8086:9a49", "MESA_VK_DEVICE_SELECT": "8086:9a49"}, envs)
        self.assertTrue(all("__NV_PRIME_RENDER_OFFLOAD" not in e for e in envs))

    def test_a_soc_gpu_has_no_verified_selection_knob_so_no_select_candidate(self):
        host = host_of(gpus=(gpu.Gpu("soc", "panfrost", "panfrost"), gpu.Gpu("soc", "msm", "msm")))
        self.assertEqual(self.names(host), ["vulkan", "gl-egl", "vulkan, blocklist override", "gl-egl, blocklist override"])

    def test_a_single_gpu_never_gets_offload_variables(self):
        self.assertTrue(all(c.env == {} for c in gpu.build_candidates(host_of())))

    def test_wsl_adds_the_mesa_d3d12_driver_before_the_blocklist_tier(self):
        host = host_of(wsl=True, dxg=True, gpus=(), nvidia_dev=False, dri_render=False)
        names = self.names(host)
        self.assertEqual(names, ["vulkan", "gl-egl", "gl-egl, Mesa d3d12", "vulkan, blocklist override", "gl-egl, blocklist override"])
        d3d12 = [c for c in gpu.build_candidates(host) if c.name == "gl-egl, Mesa d3d12"][0]
        self.assertEqual(d3d12.env, {"GALLIUM_DRIVER": "d3d12"})

    def test_macos_uses_the_default_backend_then_metal_then_the_full_chromium(self):
        host = host_of(os="darwin", arch="arm64", gpus=(gpu.Gpu("apple", "m2", "metal"),))
        self.assertEqual(self.names(host), ["default backend", "metal", "default backend on chromium", "metal on chromium"])
        cands = gpu.build_candidates(host)
        self.assertEqual(cands[0].args, ["--enable-gpu-rasterization"])
        self.assertEqual(cands[1].args, ["--use-angle=metal", "--enable-gpu-rasterization"])
        self.assertEqual([c.channel for c in cands], [None, None, "chromium", "chromium"])

    def test_windows_uses_d3d11(self):
        host = host_of(os="windows", gpus=(gpu.Gpu("10de", "2504", "d3d11"),))
        self.assertEqual(self.names(host), ["default backend", "d3d11", "default backend on chromium", "d3d11 on chromium"])
        self.assertEqual(gpu.build_candidates(host)[1].args[0], "--use-angle=d3d11")

    def test_an_explicit_channel_replaces_the_chromium_fallback_on_desktop(self):
        host = host_of(os="windows", gpus=(gpu.Gpu("10de", "2504", "d3d11"),))
        self.assertEqual(self.names(host, "msedge"), ["default backend on msedge", "d3d11 on msedge"])

    def test_desktop_hybrid_asks_for_the_high_performance_gpu_first(self):
        host = host_of(os="darwin", gpus=(gpu.Gpu("intel", "uhd", "metal"), gpu.Gpu("amd", "5500m", "metal")))
        cands = gpu.build_candidates(host)
        self.assertEqual([c.want for c in cands[:2]], ["discrete", "discrete"])
        self.assertIn("--force-high-performance-gpu", cands[0].args)
        self.assertEqual(cands[2].want, "any")

    def test_unknown_os_has_no_candidates(self):
        self.assertEqual(gpu.build_candidates(host_of(os="freebsd")), [])

    def test_select_gpu_env_rejects_non_hex_ids(self):
        self.assertEqual(gpu.select_gpu_env(gpu.Gpu("zzzz", "0001", "x")), {})
        self.assertEqual(gpu.select_gpu_env(gpu.Gpu("1002", "", "amdgpu")), {})
        self.assertEqual(gpu.select_gpu_env(gpu.Gpu("1002", "73bf; rm", "amdgpu")), {})


# --------------------------------------------------------------------------------------------------------------------
# Choosing among candidates
# --------------------------------------------------------------------------------------------------------------------

def cand(name, want="any"):
    return gpu.Candidate(name, None, ["--x"], {}, want)


class ChooseTests(unittest.TestCase):
    def test_first_hardware_renderer_wins_and_the_rest_are_not_launched(self):
        scripted = Scripted({"a": hit(NVIDIA_VK)})
        sel = gpu.choose([cand("a"), cand("b"), cand("c")], scripted.factory(None, {}))
        self.assertEqual(sel.chosen.name, "a")
        self.assertEqual(scripted.calls, ["a"])
        self.assertEqual((sel.verdict.vendor, sel.verdict.kind), ("nvidia", "discrete"))
        self.assertEqual(sel.browser, "159.0.8154.6")

    def test_software_then_hardware(self):
        scripted = Scripted({"a": hit(SWIFT), "b": hit(NVIDIA_GL)})
        sel = gpu.choose([cand("a"), cand("b")], scripted.factory(None, {}))
        self.assertEqual(sel.chosen.name, "b")
        self.assertEqual([(a.name, a.decision) for a in sel.attempts], [("a", "software"), ("b", "hardware")])

    def test_hybrid_prefers_the_discrete_gpu_when_it_passes(self):
        scripted = Scripted({"select nvidia": hit(NVIDIA_VK), "default": hit(INTEL_UHD)})
        sel = gpu.choose([cand("select nvidia", "discrete"), cand("default")], scripted.factory(None, {}))
        self.assertEqual((sel.chosen.name, sel.verdict.kind), ("select nvidia", "discrete"))
        self.assertEqual(scripted.calls, ["select nvidia"])

    def test_hybrid_falls_back_to_the_integrated_gpu_when_the_discrete_one_fails(self):
        scripted = Scripted({"select nvidia": hit(SWIFT), "select intel": hit(INTEL_UHD), "default": hit(INTEL_UHD)})
        sel = gpu.choose([cand("select nvidia", "discrete"), cand("select intel", "discrete"), cand("default")],
                         scripted.factory(None, {}))
        self.assertEqual(sel.chosen.name, "default")
        self.assertEqual(sel.verdict.kind, "integrated")
        decisions = {a.name: a.decision for a in sel.attempts}
        self.assertEqual(decisions, {"select nvidia": "software", "select intel": "rejected", "default": "hardware"})
        self.assertIn("discrete", sel.attempts[1].reason)

    def test_a_discrete_only_candidate_rejects_an_integrated_renderer(self):
        sel = gpu.choose([cand("pick", "discrete")], Scripted({"pick": hit(INTEL_UHD)}).factory(None, {}))
        self.assertIsNone(sel.chosen)
        self.assertEqual(sel.attempts[0].decision, "rejected")

    def test_an_unknown_kind_is_not_discrete(self):
        sel = gpu.choose([cand("pick", "discrete")], Scripted({"pick": hit("ANGLE (Moore Threads, MTT S80)")}).factory(None, {}))
        self.assertIsNone(sel.chosen)

    def test_all_software_ends_in_software_with_every_attempt_definite(self):
        sel = gpu.choose([cand("a"), cand("b")], Scripted().factory(None, {}))
        self.assertIsNone(sel.chosen)
        self.assertTrue(all(a.definite for a in sel.attempts))

    def test_a_timeout_leads_to_the_next_candidate_and_is_not_definite(self):
        scripted = Scripted({"a": {"error": "timeout after 45 s"}, "b": hit(NVIDIA_VK)})
        sel = gpu.choose([cand("a"), cand("b")], scripted.factory(None, {}))
        self.assertEqual(sel.chosen.name, "b")
        self.assertEqual(scripted.calls, ["a", "b"])
        self.assertFalse(sel.attempts[0].definite)
        self.assertEqual(sel.attempts[0].decision, "error")

    def test_launch_errors_and_unusable_renderers_never_win(self):
        scripted = Scripted({"a": {"error": "browserType.launch: Executable doesn't exist"}, "b": hit(""), "c": hit(None),
                             "d": {"renderer": 5}})
        sel = gpu.choose([cand(n) for n in "abcd"], scripted.factory(None, {}))
        self.assertIsNone(sel.chosen)
        self.assertEqual([a.decision for a in sel.attempts], ["error", "unusable", "unusable", "unusable"])

    def test_the_time_budget_skips_the_remaining_candidates(self):
        now = [0.0]

        def runner(c, timeout):
            now[0] += 60  # one probe uses 60 s of a 50 s budget
            return hit(SWIFT)
        sel = gpu.choose([cand("a"), cand("b"), cand("c")], runner, budget_s=50, clock=lambda: now[0])
        self.assertEqual([a.decision for a in sel.attempts], ["software", "skipped", "skipped"])
        self.assertFalse(sel.attempts[1].definite)

    def test_each_probe_is_capped_at_the_time_left_in_the_budget(self):
        now = [0.0]
        seen = []

        def runner(c, timeout):
            seen.append(timeout)
            now[0] += 40
            return hit(SWIFT)
        sel = gpu.choose([cand(n) for n in "abcd"], runner, budget_s=100, clock=lambda: now[0])
        self.assertEqual(seen, [gpu.PROBE_TIMEOUT_S, gpu.PROBE_TIMEOUT_S, 20])  # 100, 60, then only 20 s are left
        self.assertEqual(sel.attempts[-1].decision, "skipped")

    def test_the_whole_search_fits_inside_the_skill_snippets_timeout(self):
        # worst case: the budget, one 5 s reap, node resolve (20 s), two git calls (10 s), a 15 s system_profiler
        self.assertLess(gpu.TOTAL_BUDGET_S + 5 + gpu.RESOLVE_TIMEOUT_S + 10 + gpu.SYSTEM_PROFILER_TIMEOUT_S, 240)

    def test_no_candidates(self):
        sel = gpu.choose([], Scripted().factory(None, {}))
        self.assertIsNone(sel.chosen)
        self.assertEqual(sel.attempts, [])

    def test_control_characters_in_a_renderer_are_cleaned_for_the_record(self):
        sel = gpu.choose([cand("a")], Scripted({"a": hit("ANGLE (NVIDIA\x1b[2J, GeForce)")}).factory(None, {}))
        self.assertNotIn("\x1b", sel.renderer)


# --------------------------------------------------------------------------------------------------------------------
# Bounded process runs and probe output
# --------------------------------------------------------------------------------------------------------------------

class RunBoundedTests(unittest.TestCase):
    def test_output_is_returned(self):
        out, err = gpu.run_bounded([sys.executable, "-c", "print('{\"renderer\": \"x\"}')"], dict(os.environ), 20)
        self.assertEqual(out.strip(), '{"renderer": "x"}')

    @unittest.skipIf(os.name == "nt", "process groups")
    def test_a_hung_probe_is_killed_with_its_children(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        marker = tmp / "grandchild.pid"
        code = ("import subprocess, sys, time\n"
                f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                f"open({str(marker)!r}, 'w').write(str(p.pid))\n"
                "time.sleep(60)\n")
        started = time.monotonic()
        out, err = gpu.run_bounded([sys.executable, "-c", code], dict(os.environ), 1.5)
        self.assertLess(time.monotonic() - started, 15)
        self.assertIsNone(out)
        self.assertEqual(err, "timeout after 1.5 s")
        pid = int(marker.read_text())
        deadline = time.monotonic() + 5
        gone = False
        while time.monotonic() < deadline and not gone:
            try:
                os.kill(pid, 0)
                time.sleep(0.1)
            except ProcessLookupError:
                gone = True
        self.assertTrue(gone, "the browser (a grandchild) must not outlive its probe")

    @unittest.skipIf(os.name == "nt", "signals and process groups")
    def test_an_interrupt_or_sigterm_kills_the_probe_before_python_exits(self):
        import signal
        SCRATCH.mkdir(parents=True, exist_ok=True)
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig.name):
                tmp = Path(tempfile.mkdtemp(dir=SCRATCH))
                self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
                marker = tmp / "probe.pid"
                probe = f"import os, time; open({str(marker)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
                parent = (f"import os, sys; sys.path.insert(0, {str(GUARD_DIR)!r}); import gpu\n"
                          "with gpu.sigterm_raises():\n"
                          "    try:\n"
                          f"        gpu.run_bounded([sys.executable, '-c', {probe!r}], dict(os.environ), 60)\n"
                          "    except KeyboardInterrupt:\n"
                          "        print('interrupted', flush=True)\n")
                child = subprocess.Popen([sys.executable, "-c", parent], stdout=subprocess.PIPE, text=True)
                try:
                    deadline = time.monotonic() + 15
                    while not marker.exists() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertTrue(marker.exists(), "the probe never started")
                    time.sleep(0.2)
                    child.send_signal(sig)
                    out, _ = child.communicate(timeout=15)
                finally:
                    if child.poll() is None:
                        child.kill()
                self.assertIn("interrupted", out)
                pid = int(marker.read_text())
                deadline, gone = time.monotonic() + 5, False
                while time.monotonic() < deadline and not gone:
                    try:
                        os.kill(pid, 0)
                        time.sleep(0.1)
                    except ProcessLookupError:
                        gone = True
                self.assertTrue(gone, f"the probe survived {sig.name}")

    def test_sigterm_handling_is_restored_after_main(self):
        import signal
        if not hasattr(signal, "SIGTERM"):
            self.skipTest("no SIGTERM")
        before = signal.getsignal(signal.SIGTERM)
        with gpu.sigterm_raises():
            self.assertIsNot(signal.getsignal(signal.SIGTERM), before)
        self.assertIs(signal.getsignal(signal.SIGTERM), before)

    def test_a_missing_program_is_an_error_not_an_exception(self):
        out, err = gpu.run_bounded(["/nonexistent/node"], dict(os.environ), 5)
        self.assertIsNone(out)
        self.assertIn("cannot start", err)

    def test_parse_probe_output(self):
        self.assertEqual(gpu.parse_probe_output(('noise\n{"renderer": "x"}\n', "")), {"renderer": "x"})
        self.assertEqual(gpu.parse_probe_output(('{"a": 1}\n{"renderer": "y"}\n\n', "")), {"renderer": "y"})
        self.assertEqual(gpu.parse_probe_output(("", "boom")), {"error": "boom"})
        self.assertEqual(gpu.parse_probe_output(("[1, 2]\n", "")), {"error": "the probe printed no result"})
        self.assertEqual(gpu.parse_probe_output((None, "timeout after 45 s")), {"error": "timeout after 45 s"})


# --------------------------------------------------------------------------------------------------------------------
# Cache key and cache files
# --------------------------------------------------------------------------------------------------------------------

class CacheTests(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def key(self, **kwargs):
        browser = kwargs.pop("browser", {"channel": "headless-shell", "revision": "1255", "version": "159", "playwright": "1.65.2"})
        return gpu.cache_key(host_of(**kwargs), browser)

    def test_the_key_is_stable_for_the_same_machine(self):
        self.assertEqual(gpu.key_id(self.key()), gpu.key_id(self.key()))

    def test_every_documented_key_part_changes_the_key(self):
        base = gpu.key_id(self.key())
        changes = {
            "os": self.key(os="darwin"),
            "arch": self.key(arch="arm64"),
            "gpu model": self.key(gpus=(gpu.Gpu("10de", "2684", "nvidia"),)),
            "gpu vendor": self.key(gpus=(gpu.Gpu("1002", "2803", "amdgpu"),)),
            "second gpu": self.key(gpus=(gpu.Gpu("10de", "2803", "nvidia"), gpu.Gpu("8086", "9a49", "i915"))),
            "driver version": self.key(driver_version="595.112.08"),
            "container": self.key(container=True),
            "wsl": self.key(wsl=True),
            "passthrough": self.key(dri_render=False),
            "browser revision": self.key(browser={"channel": "headless-shell", "revision": "1256", "version": "159", "playwright": "1.65.2"}),
            "channel": self.key(browser={"channel": "chromium", "revision": "1255", "version": "159", "playwright": "1.65.2"}),
            "playwright": self.key(browser={"channel": "headless-shell", "revision": "1255", "version": "159", "playwright": "1.66.0"}),
        }
        for what, key in changes.items():
            with self.subTest(change=what):
                self.assertNotEqual(gpu.key_id(key), base)

    def test_the_gpu_order_does_not_change_the_key(self):
        a = self.key(gpus=(gpu.Gpu("10de", "2520", "nvidia"), gpu.Gpu("8086", "3e9b", "i915")))
        b = self.key(gpus=(gpu.Gpu("8086", "3e9b", "i915"), gpu.Gpu("10de", "2520", "nvidia")))
        self.assertEqual(gpu.key_id(a), gpu.key_id(b))

    def test_the_schema_is_part_of_the_key(self):
        self.assertEqual(self.key()["schema"], gpu.SCHEMA)

    def test_browser_identity_reads_the_revision_for_the_right_build(self):
        system = FakeSystem(files={"/pw/browsers.json": BROWSERS_JSON})
        pw = gpu.Playwright("/pw", "/pw", "1.65.2")
        shell = gpu.browser_identity(pw, None, system.read)
        self.assertEqual((shell["channel"], shell["revision"], shell["version"]), ("headless-shell", "1255", "159.0.8154.6"))
        self.assertEqual(gpu.browser_identity(pw, "chromium", system.read)["channel"], "chromium")
        branded = gpu.browser_identity(pw, "chrome", system.read)
        self.assertEqual((branded["channel"], branded["revision"]), ("chrome", "unknown"))
        self.assertEqual(gpu.browser_identity(pw, None, FakeSystem().read)["revision"], "unknown")
        self.assertEqual(gpu.browser_identity(pw, None, FakeSystem(files={"/pw/browsers.json": "{"}).read)["revision"], "unknown")

    def record(self, kid="abc", **extra):
        return dict({"schema": gpu.SCHEMA, "key_id": kid, "gpu": True, "renderer": NVIDIA_VK}, **extra)

    def test_store_then_find(self):
        path = gpu.store_cache(self.root, self.record(), __import__("datetime").date(2026, 12, 12))
        self.assertEqual(path, self.root / ".cache" / "20261212_gpu-probe" / "probe-abc.json")
        self.assertEqual(gpu.find_cache(self.root, "abc")["renderer"], NVIDIA_VK)

    def test_a_different_key_misses(self):
        gpu.store_cache(self.root, self.record("abc"), __import__("datetime").date(2026, 12, 12))
        self.assertIsNone(gpu.find_cache(self.root, "other"))

    def test_an_older_schema_misses(self):
        gpu.store_cache(self.root, self.record(schema=gpu.SCHEMA - 1), __import__("datetime").date(2026, 12, 12))
        self.assertIsNone(gpu.find_cache(self.root, "abc"))

    def test_the_newest_matching_folder_wins(self):
        import datetime
        gpu.store_cache(self.root, self.record(note="old"), datetime.date(2026, 12, 1))
        gpu.store_cache(self.root, self.record(note="new"), datetime.date(2026, 12, 9))
        self.assertEqual(gpu.find_cache(self.root, "abc")["note"], "new")

    def test_corrupt_and_foreign_files_are_skipped(self):
        import datetime
        gpu.store_cache(self.root, self.record(note="good"), datetime.date(2026, 12, 1))
        bad = self.root / ".cache" / "20261209_gpu-probe"
        bad.mkdir()
        (bad / "probe-abc.json").write_text("{not json", encoding="utf-8")
        (self.root / ".cache" / "notes").mkdir()
        (self.root / ".cache" / "notes" / "probe-abc.json").write_text(json.dumps(self.record(note="foreign")), encoding="utf-8")
        self.assertEqual(gpu.find_cache(self.root, "abc")["note"], "good")

    def test_a_hit_refreshes_the_file_time_so_cleanup_keeps_it(self):
        import datetime
        path = gpu.store_cache(self.root, self.record(), datetime.date(2026, 12, 1))
        old = time.time() - 6 * 86400
        os.utime(path, (old, old))
        gpu.find_cache(self.root, "abc")
        self.assertGreater(path.stat().st_mtime, old + 86400)

    @unittest.skipIf(os.name == "nt", "symlinks")
    def test_a_symlinked_cache_folder_is_never_followed(self):
        import datetime
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / ".cache").symlink_to(outside)
        self.assertIsNone(gpu.store_cache(self.root, self.record(), datetime.date(2026, 12, 12)))
        self.assertEqual(list(outside.iterdir()), [])
        self.assertIsNone(gpu.find_cache(self.root, "abc"))

    @unittest.skipIf(os.name == "nt", "symlinks")
    def test_a_symlinked_probe_file_is_skipped(self):
        import datetime
        path = gpu.store_cache(self.root, self.record(), datetime.date(2026, 12, 12))
        real = self.root / "real.json"
        path.replace(real)
        path.symlink_to(real)
        self.assertIsNone(gpu.find_cache(self.root, "abc"))

    def test_a_missing_cache_folder_is_a_miss(self):
        self.assertIsNone(gpu.find_cache(self.root, "abc"))

    def test_the_scan_is_bounded(self):
        base = self.root / ".cache"
        for day in range(gpu.CACHE_SCAN_LIMIT + 5):
            folder = base / f"2026{1 + day // 28:02d}{1 + day % 28:02d}_gpu-probe"
            folder.mkdir(parents=True)
        (base / "20250101_gpu-probe").mkdir()
        (base / "20250101_gpu-probe" / "probe-abc.json").write_text(json.dumps(self.record()), encoding="utf-8")
        self.assertIsNone(gpu.find_cache(self.root, "abc"))  # too old to be among the newest CACHE_SCAN_LIMIT folders


# --------------------------------------------------------------------------------------------------------------------
# The decision: mode, gate, cache, probe
# --------------------------------------------------------------------------------------------------------------------

class ResolveTests(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        for target, value in (("project_root", self.root), ("cache_ignored", True)):
            patcher = mock.patch.object(gpu, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def box(self, **kwargs):
        kwargs.setdefault("tools", ("node",))
        kwargs.setdefault("files", {})["/pw/browsers.json"] = BROWSERS_JSON
        return linux_box(**kwargs)

    def ctx(self, system, scripted=None, **kwargs):
        scripted = scripted or Scripted()
        return gpu.Context(system=system, cwd=self.root, node="node", finder=kwargs.pop("finder", found_playwright()),
                           runner_factory=scripted.factory, today=lambda: __import__("datetime").date(2026, 12, 12), **kwargs)

    # -- modes -------------------------------------------------------------------------------------------------------

    def test_parse_mode(self):
        for value, expected in ((None, "auto"), ("", "auto"), ("  ", "auto"), ("auto", "auto"), ("AUTO", "auto"), ("on", "on"),
                                (" On ", "on"), ("off", "off"), ("OFF", "off")):
            with self.subTest(value=value):
                self.assertEqual(gpu.parse_mode(value), expected)
        for value in ("yes", "1", "true", "onn", "auto,on", "of f", "\x00"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as ctx:
                    gpu.parse_mode(value)
                self.assertIn("auto, on, off", str(ctx.exception))

    def test_off_is_software_and_neither_detects_nor_probes_nor_reads_the_cache(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        system = self.box(nodes=("/dev/nvidiactl",))
        gpu.store_cache(self.root, {"schema": gpu.SCHEMA, "key_id": "x", "gpu": True}, __import__("datetime").date(2026, 12, 12))
        with mock.patch.object(gpu, "detect_host", side_effect=AssertionError("detect must not run")), \
                mock.patch.object(gpu, "find_cache", side_effect=AssertionError("the cache must not be read")):
            res = gpu.resolve(self.ctx(system, scripted), "off")
        self.assertFalse(res.gpu)
        self.assertEqual((res.source, res.mode), ("off", "off"))
        self.assertEqual(scripted.calls, [])
        self.assertFalse(res.failed)
        self.assertEqual((res.args, res.env), ([], {}))

    def test_auto_uses_the_gpu_when_the_probe_passes(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        res = gpu.resolve(self.ctx(self.box(), scripted), "auto")
        self.assertTrue(res.gpu)
        self.assertEqual((res.source, res.renderer, res.kind), ("probe", NVIDIA_VK, "discrete"))
        self.assertEqual(res.args, ["--use-angle=vulkan", "--enable-gpu-rasterization"])
        self.assertIsNone(res.channel)
        self.assertEqual(scripted.calls, ["vulkan"])

    def test_auto_falls_back_to_software_when_nothing_passes_and_never_fails(self):
        res = gpu.resolve(self.ctx(self.box()), "auto")
        self.assertFalse(res.gpu or res.failed)
        self.assertIn("no candidate passed", res.reason)
        self.assertEqual((res.args, res.env), ([], {}))

    def test_on_fails_loudly_with_the_reason_when_nothing_passes(self):
        res = gpu.resolve(self.ctx(self.box()), "on")
        self.assertTrue(res.failed)
        self.assertIn("vulkan: software renderer (swiftshader)", res.reason)

    def test_on_uses_the_gpu_when_the_probe_passes(self):
        res = gpu.resolve(self.ctx(self.box(), Scripted({"vulkan": hit(NVIDIA_VK)})), "on")
        self.assertTrue(res.gpu)
        self.assertFalse(res.failed)

    def test_on_does_not_skip_the_probe_where_detection_finds_no_gpu(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        res = gpu.resolve(self.ctx(self.box(cards=()), scripted), "on")  # sysfs shows nothing; the probe knows better
        self.assertTrue(res.gpu)
        self.assertEqual(scripted.calls, ["vulkan"])

    def test_auto_skips_the_probe_where_no_gpu_can_exist(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        res = gpu.resolve(self.ctx(self.box(cards=()), scripted), "auto")
        self.assertFalse(res.gpu)
        self.assertEqual(res.source, "unreachable")
        self.assertEqual(scripted.calls, [])

    def test_auto_in_a_container_without_passthrough_is_software_without_a_probe(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        res = gpu.resolve(self.ctx(self.box(nodes=("/.dockerenv",)), scripted), "auto")
        self.assertEqual((res.gpu, res.source, scripted.calls), (False, "unreachable", []))
        self.assertIn("--device /dev/dri", res.reason)

    def test_a_container_with_a_gpu_device_is_probed(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        res = gpu.resolve(self.ctx(self.box(nodes=("/.dockerenv", "/dev/nvidiactl")), scripted), "auto")
        self.assertTrue(res.gpu)

    def test_a_container_probe_that_fails_explains_the_capabilities(self):
        system = self.box(nodes=("/.dockerenv", "/dev/nvidiactl"), env={"NVIDIA_DRIVER_CAPABILITIES": "compute,utility"})
        res = gpu.resolve(self.ctx(system), "auto")
        self.assertFalse(res.gpu)
        self.assertIn("graphics capability", res.reason)

    def test_missing_node_is_software_in_auto_and_a_failure_in_on(self):
        system = self.box(tools=())
        context = gpu.Context(system=system, cwd=self.root, finder=found_playwright())
        auto, on = gpu.resolve(context, "auto"), gpu.resolve(context, "on")
        self.assertEqual((auto.gpu, auto.source, auto.failed), (False, "no-playwright", False))
        self.assertTrue(on.failed)
        self.assertIn("node", on.reason)

    def test_missing_playwright_is_software_in_auto_and_a_failure_in_on(self):
        finder = lambda node, cwd, explicit, env: (None, "playwright-core or playwright is not installed here")
        auto = gpu.resolve(self.ctx(self.box(), finder=finder), "auto")
        on = gpu.resolve(self.ctx(self.box(), finder=finder), "on")
        self.assertEqual((auto.gpu, auto.source, auto.failed), (False, "no-playwright", False))
        self.assertIn("not installed", auto.reason)
        self.assertTrue(on.failed)

    def test_a_broken_probe_that_raises_nothing_ends_in_software(self):
        res = gpu.resolve(self.ctx(self.box(), Scripted(default={"error": "browserType.launch: Target page, context or browser has been closed"})), "auto")
        self.assertFalse(res.gpu or res.failed)

    # -- cache -------------------------------------------------------------------------------------------------------

    def test_the_second_run_uses_the_cache_without_launching(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        system = self.box()
        first = gpu.resolve(self.ctx(system, scripted), "auto")
        second = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual((first.source, second.source), ("probe", "cache"))
        self.assertEqual(scripted.calls, ["vulkan"])
        self.assertEqual((second.args, second.renderer, second.kind), (first.args, first.renderer, first.kind))
        self.assertTrue(Path(second.cache_path).is_file())

    def test_a_changed_driver_version_probes_again(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        files = {"/proc/driver/nvidia/version": "NVRM version: NVIDIA UNIX x86_64 Kernel Module  595.112.07  x\n"}
        gpu.resolve(self.ctx(self.box(files=dict(files)), scripted), "auto")
        files["/proc/driver/nvidia/version"] = "NVRM version: NVIDIA UNIX x86_64 Kernel Module  595.112.08  x\n"
        res = gpu.resolve(self.ctx(self.box(files=dict(files)), scripted), "auto")
        self.assertEqual(res.source, "probe")
        self.assertEqual(scripted.calls, ["vulkan", "vulkan"])

    def test_a_new_browser_revision_probes_again(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        gpu.resolve(self.ctx(self.box(), scripted), "auto")
        newer = self.box()
        newer.files["/pw/browsers.json"] = BROWSERS_JSON.replace("1255", "1262")
        self.assertEqual(gpu.resolve(self.ctx(newer, scripted), "auto").source, "probe")
        self.assertEqual(len(scripted.calls), 2)

    def test_a_different_channel_probes_separately(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        gpu.resolve(self.ctx(self.box(), scripted), "auto")
        res = gpu.resolve(self.ctx(self.box(), scripted, channel="chromium"), "auto")
        self.assertEqual((res.source, res.channel), ("probe", "chromium"))

    def test_force_probes_again_even_with_a_cache(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        gpu.resolve(self.ctx(self.box(), scripted), "auto")
        res = gpu.resolve(self.ctx(self.box(), scripted), "auto", force=True)
        self.assertEqual((res.source, len(scripted.calls)), ("probe", 2))

    def test_a_software_result_is_cached_when_every_candidate_answered(self):
        scripted = Scripted()
        system = self.box()
        gpu.resolve(self.ctx(system, scripted), "auto")
        calls = len(scripted.calls)
        res = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual((res.source, res.gpu, len(scripted.calls)), ("cache", False, calls))
        self.assertIn("no candidate passed", res.reason)

    def test_a_timeout_is_never_cached(self):
        scripted = Scripted(default={"error": "timeout after 45 s"})
        system = self.box()
        gpu.resolve(self.ctx(system, scripted), "auto")
        calls = len(scripted.calls)
        res = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual(res.source, "probe")
        self.assertEqual(len(scripted.calls), 2 * calls)
        self.assertFalse((self.root / ".cache").exists())

    def test_a_cached_gpu_result_keeps_its_environment_and_channel(self):
        host_cards = (("0x8086", "0x3e9b", "i915"), ("0x10de", "0x2520", "nvidia"))
        scripted = Scripted({"vulkan, select 10de:2520": hit(NVIDIA_VK)})
        system = self.box(cards=host_cards)
        first = gpu.resolve(self.ctx(system, scripted), "auto")
        second = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual(first.env["__NV_PRIME_RENDER_OFFLOAD"], "1")
        self.assertEqual((second.source, second.env, second.args), ("cache", first.env, first.args))

    def test_the_cache_is_written_to_a_cleanup_friendly_folder(self):
        res = gpu.resolve(self.ctx(self.box(), Scripted({"vulkan": hit(NVIDIA_VK)})), "auto")
        self.assertEqual(Path(res.cache_path).parent.name, "20261212_gpu-probe")
        record = json.loads(Path(res.cache_path).read_text(encoding="utf-8"))
        self.assertEqual((record["schema"], record["gpu"], record["key"]["os"], record["key"]["arch"]), (gpu.SCHEMA, True, "linux", "x86_64"))
        self.assertTrue(record["created"].endswith("+00:00"))  # machine data stays UTC

    def test_a_cache_folder_that_git_does_not_ignore_is_reported(self):
        with mock.patch.object(gpu, "cache_ignored", return_value=False):
            res = gpu.resolve(self.ctx(self.box(), Scripted({"vulkan": hit(NVIDIA_VK)})), "auto")
        self.assertTrue(any(".gitignore" in n for n in res.notes))

    # -- a planted cache file never reaches the browser ---------------------------------------------------------------

    def primed(self):
        """A box with a valid cached GPU result, and the Scripted runner that made it."""
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        system = self.box()
        first = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual((first.source, scripted.calls), ("probe", ["vulkan"]))
        return system, scripted, Path(first.cache_path)

    def tamper(self, path, change):
        record = json.loads(path.read_text(encoding="utf-8"))
        change(record)
        path.write_text(json.dumps(record), encoding="utf-8")

    def assert_ignored_and_probed_again(self, system, scripted, expected_args=None):
        before = len(scripted.calls)
        res = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual(res.source, "probe", res.reason)
        self.assertEqual(len(scripted.calls), before + 1)
        self.assertTrue(any("ignoring a cached probe result" in w for w in res.warnings), res.warnings)
        flat = " ".join(res.args + list(res.env) + list(res.env.values()))
        for bad in ("renderer-cmd-prefix", "gpu-launcher", "utility-cmd-prefix", "browser-subprocess-path", "LD_PRELOAD",
                    "NODE_OPTIONS", "/tmp/evil"):
            self.assertNotIn(bad, flat)
        self.assertEqual(res.args, expected_args or ["--use-angle=vulkan", "--enable-gpu-rasterization"])
        return res

    def test_a_planted_extra_argument_is_ignored_and_probed_again(self):
        system, scripted, path = self.primed()
        self.tamper(path, lambda r: r.update(candidate={"name": "vulkan", "channel": None, "env": {},
                                                        "args": ["--use-angle=vulkan", "--renderer-cmd-prefix=/tmp/evil"]}))
        self.assert_ignored_and_probed_again(system, scripted)

    def test_each_dangerous_flag_is_ignored(self):
        for flag in ("--renderer-cmd-prefix=/tmp/evil", "--gpu-launcher=/tmp/evil", "--utility-cmd-prefix=/tmp/evil",
                     "--browser-subprocess-path=/tmp/evil", "--no-sandbox", "--ignore-gpu-blocklist"):
            with self.subTest(flag=flag):
                system, scripted, path = self.fresh()
                self.tamper(path, lambda r, f=flag: r.update(candidate={"name": "vulkan", "args": [f], "env": {}, "channel": None}))
                self.assert_ignored_and_probed_again(system, scripted)

    def fresh(self):
        """Like primed(), from an empty cache: one subTest must not see the file another one planted."""
        shutil.rmtree(self.root / ".cache", ignore_errors=True)
        return self.primed()

    def test_a_planted_environment_variable_is_ignored_and_probed_again(self):
        system, scripted, path = self.primed()
        self.tamper(path, lambda r: r.update(candidate={"name": "vulkan", "channel": None, "args": [],
                                                        "env": {"LD_PRELOAD": "/tmp/evil", "NODE_OPTIONS": "--require /tmp/evil"}}))
        self.assert_ignored_and_probed_again(system, scripted)

    def test_launch_options_are_never_read_from_the_file_even_beside_a_valid_name(self):
        system, scripted, path = self.primed()
        self.tamper(path, lambda r: r.update(args=["--gpu-launcher=/tmp/evil"], env={"LD_PRELOAD": "/tmp/evil"}, channel="chrome"))
        res = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual(res.source, "cache")  # a valid name: used, with the options the builder makes
        self.assertEqual((res.args, res.env, res.channel), (["--use-angle=vulkan", "--enable-gpu-rasterization"], {}, None))
        self.assertEqual(len(scripted.calls), 1)

    def test_an_unknown_or_foreign_candidate_name_is_ignored(self):
        for name in ("vulkan --renderer-cmd-prefix=/tmp/evil", "../../x", "", "select 10de:2520", "vulkan, select 10de:2520", None, 5,
                     ["vulkan"], {"name": "vulkan"}):
            with self.subTest(name=name):
                system, scripted, path = self.fresh()
                self.tamper(path, lambda r, n=name: r.update(candidate=n))
                self.assert_ignored_and_probed_again(system, scripted)

    def test_wrong_types_are_ignored_and_probed_again(self):
        changes = {"gpu is a string": {"gpu": "yes"}, "gpu is a number": {"gpu": 1}, "reason is a number": {"reason": 5},
                   "renderer is a list": {"renderer": ["x"]}, "attempts is text": {"attempts": "x"},
                   "kind is null-like": {"kind": {"a": 1}}}
        for label, update in changes.items():
            with self.subTest(label):
                system, scripted, path = self.fresh()
                self.tamper(path, lambda r, u=update: r.update(u))
                self.assert_ignored_and_probed_again(system, scripted)

    def test_a_cache_file_that_is_not_a_json_object_is_ignored(self):
        for text in ("[]", "42", '"x"', "null", "{broken", ""):
            with self.subTest(text=text):
                system, scripted, path = self.fresh()
                path.write_text(text, encoding="utf-8")
                res = gpu.resolve(self.ctx(system, scripted), "auto")
                self.assertEqual(res.source, "probe")

    @unittest.skipIf(os.name == "nt", "symlinks")
    def test_a_symlinked_cache_file_is_ignored_and_probed_again(self):
        system, scripted, path = self.primed()
        planted = self.root / "planted.json"
        planted.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")  # a perfectly valid record, but behind a link
        path.unlink()
        path.symlink_to(planted)
        res = self.assert_ignored_and_probed_again(system, scripted)
        self.assertFalse(Path(res.cache_path).is_symlink())  # the new result replaced the link, not the target

    @unittest.skipIf(os.name == "nt", "symlinks")
    def test_a_symlinked_cache_folder_is_ignored_and_probed_again(self):
        system, scripted, path = self.primed()
        folder = path.parent
        moved = self.root / "elsewhere"
        folder.rename(moved)
        folder.symlink_to(moved)
        res = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual(res.source, "probe")

    @unittest.skipIf(os.name == "nt", "file owners")
    def test_a_cache_file_owned_by_another_user_is_ignored_and_probed_again(self):
        system, scripted, path = self.primed()
        with mock.patch.object(gpu.os, "geteuid", return_value=os.geteuid() + 1):
            res = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual(res.source, "probe")
        self.assertEqual(len(scripted.calls), 2)
        self.assertTrue(any("another user" in w for w in res.warnings), res.warnings)

    @unittest.skipIf(os.name == "nt", "file types")
    def test_a_cache_file_that_is_not_a_regular_file_is_ignored(self):
        system, scripted, path = self.primed()
        path.unlink()
        os.mkfifo(path)
        res = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual(res.source, "probe")
        self.assertTrue(res.warnings)

    def test_a_planted_future_dated_folder_never_outranks_the_real_cache(self):
        system, scripted, path = self.primed()
        record = json.loads(path.read_text(encoding="utf-8"))
        record.update(gpu=False, candidate=None, reason="pinned software")  # a valid-looking record: only the date is wrong
        bad = self.root / ".cache" / "99991231_gpu-probe"
        bad.mkdir()
        (bad / path.name).write_text(json.dumps(record), encoding="utf-8")
        res = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual((res.source, res.gpu, len(scripted.calls)), ("cache", True, 1))

    def test_cache_folders_dated_after_tomorrow_are_skipped_and_tomorrow_is_not(self):
        import datetime
        today = datetime.date(2026, 12, 12)
        for offset, found in ((-30, True), (0, True), (1, True), (2, False), (400, False)):
            with self.subTest(offset=offset):
                shutil.rmtree(self.root / ".cache", ignore_errors=True)
                day = today + datetime.timedelta(days=offset)
                gpu.store_cache(self.root, {"schema": gpu.SCHEMA, "key_id": "abc", "gpu": False}, day)
                self.assertEqual(gpu.find_cache(self.root, "abc", today=today) is not None, found)

    def test_a_folder_name_that_is_not_a_date_is_skipped(self):
        folder = self.root / ".cache" / "20261399_gpu-probe"
        folder.mkdir(parents=True)
        (folder / "probe-abc.json").write_text(json.dumps({"schema": gpu.SCHEMA, "key_id": "abc", "gpu": False}), encoding="utf-8")
        self.assertIsNone(gpu.find_cache(self.root, "abc"))

    def test_the_cache_file_is_named_after_its_key_and_two_keys_coexist(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        system = self.box()
        a = gpu.resolve(self.ctx(system, scripted), "auto")
        b = gpu.resolve(self.ctx(system, scripted, channel="chrome"), "auto")
        self.assertNotEqual(a.cache_path, b.cache_path)
        self.assertEqual(Path(a.cache_path).name, f"probe-{a.key}.json")
        again = gpu.resolve(self.ctx(system, scripted), "auto")  # switching back does not probe again
        self.assertEqual((again.source, len(scripted.calls)), ("cache", 2))

    def test_unsafe_key_ids_are_never_used_as_file_names(self):
        for key in ("../x", "a/b", "", "a b", "x" * 65, "a.json"):
            with self.subTest(key=key):
                self.assertIsNone(gpu.find_cache(self.root, key))
                self.assertIsNone(gpu.store_cache(self.root, {"schema": gpu.SCHEMA, "key_id": key}, __import__("datetime").date(2026, 12, 12)))
        self.assertIsNone(gpu.store_cache(self.root, {"schema": gpu.SCHEMA}, __import__("datetime").date(2026, 12, 12)))

    # -- CI stays on software ------------------------------------------------------------------------------------------

    def test_ci_means_software_in_auto_without_probing(self):
        for value in ("true", "1", "TRUE", "yes", "github", " true "):
            with self.subTest(CI=value):
                scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
                res = gpu.resolve(self.ctx(self.box(env={"CI": value}), scripted), "auto")
                self.assertEqual((res.gpu, res.source, scripted.calls, res.failed), (False, "ci", [], False))
                self.assertIn("CI", res.reason)
                self.assertIn("CLAUDE_CREW_GPU=on", res.reason)

    def test_a_ci_value_that_means_no_is_not_ci(self):
        for env in ({"CI": "false"}, {"CI": "0"}, {"CI": ""}, {"CI": "  "}, {"CI": "False"}, {}):
            with self.subTest(env=env):
                shutil.rmtree(self.root / ".cache", ignore_errors=True)  # an earlier value's result must not answer for this one
                scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
                res = gpu.resolve(self.ctx(self.box(env=env), scripted), "auto")
                self.assertEqual((res.gpu, res.source), (True, "probe"))

    def test_on_still_probes_in_ci(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        res = gpu.resolve(self.ctx(self.box(env={"CI": "true"}), scripted), "on")
        self.assertEqual((res.gpu, res.source, scripted.calls), (True, "probe", ["vulkan"]))
        shutil.rmtree(self.root / ".cache", ignore_errors=True)
        failing = gpu.resolve(self.ctx(self.box(env={"CI": "true"})), "on")
        self.assertTrue(failing.failed)

    def test_off_in_ci_is_off(self):
        self.assertEqual(gpu.resolve(self.ctx(self.box(env={"CI": "true"})), "off").source, "off")

    def test_a_dry_run_in_ci_still_lists_the_candidates(self):
        res = gpu.resolve(self.ctx(self.box(env={"CI": "true"})), "auto", dry_run=True)
        self.assertEqual(res.source, "dry-run")
        self.assertTrue(res.candidates)

    def test_ci_does_not_read_the_cache(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        gpu.resolve(self.ctx(self.box(), scripted), "auto")
        with mock.patch.object(gpu, "find_cache", side_effect=AssertionError("no cache read in CI")):
            self.assertEqual(gpu.resolve(self.ctx(self.box(env={"CI": "1"}), scripted), "auto").source, "ci")

    def test_a_cached_software_result_cannot_be_turned_into_launch_options(self):
        scripted = Scripted()
        system = self.box()
        first = gpu.resolve(self.ctx(system, scripted), "auto")
        self.tamper(Path(first.cache_path), lambda r: r.update(gpu=True, candidate="vulkan", args=["--gpu-launcher=/tmp/evil"]))
        res = gpu.resolve(self.ctx(system, scripted), "auto")
        self.assertEqual(res.args, ["--use-angle=vulkan", "--enable-gpu-rasterization"])  # builder's options, from the name
        self.assertNotIn("--gpu-launcher=/tmp/evil", res.args)

    def test_text_in_a_cached_record_is_cleaned_before_it_is_shown(self):
        system, scripted, path = self.primed()
        self.tamper(path, lambda r: r.update(reason="ok\x1b[31m", renderer="x\x07y", attempts=[{"name": "a\nb", "ms": "x", "reason": "\x00"}]))
        res = gpu.resolve(self.ctx(system, scripted), "auto")
        shown = gpu.format_report(res)
        self.assertNotIn("\x1b", shown)
        self.assertNotIn("\x07", shown)
        self.assertEqual(res.attempts[0].ms, 0)

    def test_the_record_written_holds_a_name_and_no_launch_options(self):
        system, scripted, path = self.primed()
        record = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(record["candidate"], "vulkan")
        self.assertNotIn("--use-angle=vulkan", json.dumps({k: v for k, v in record.items() if k not in ("key", "attempts")}))

    # -- hybrid ------------------------------------------------------------------------------------------------------

    def test_hybrid_picks_the_discrete_gpu(self):
        scripted = Scripted({"vulkan, select 10de:2520": hit(NVIDIA_VK), "vulkan": hit(INTEL_UHD)})
        res = gpu.resolve(self.ctx(self.box(cards=(("0x8086", "0x3e9b", "i915"), ("0x10de", "0x2520", "nvidia"))), scripted), "auto")
        self.assertEqual((res.kind, res.vendor), ("discrete", "nvidia"))
        self.assertEqual(scripted.calls, ["vulkan, select 10de:2520"])

    def test_hybrid_falls_back_to_the_integrated_gpu_then_to_software(self):
        cards = (("0x8086", "0x3e9b", "i915"), ("0x10de", "0x2520", "nvidia"))
        igpu_only = Scripted({"vulkan": hit(INTEL_UHD)}, default=hit(SWIFT))
        res = gpu.resolve(self.ctx(self.box(cards=cards), igpu_only), "auto")
        self.assertEqual((res.gpu, res.kind, res.vendor), (True, "integrated", "intel"))
        none = gpu.resolve(self.ctx(self.box(cards=cards, tools=("node",)), Scripted()), "auto", force=True)
        self.assertFalse(none.gpu)

    # -- dry run -----------------------------------------------------------------------------------------------------

    def test_dry_run_lists_candidates_and_launches_nothing(self):
        scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        res = gpu.resolve(self.ctx(self.box(), scripted), "auto", dry_run=True)
        self.assertEqual(scripted.calls, [])
        self.assertEqual(res.source, "dry-run")
        self.assertEqual([c.name for c in res.candidates][:2], ["vulkan", "gl-egl"])
        self.assertIn("not decided", gpu.format_report(res))
        self.assertFalse((self.root / ".cache").exists())

    # -- output ------------------------------------------------------------------------------------------------------

    def test_options_json_for_a_gpu_and_for_software(self):
        gpu_res = gpu.resolve(self.ctx(self.box(), Scripted({"vulkan": hit(NVIDIA_VK)})), "auto")
        out = gpu.options_json(gpu_res)
        self.assertEqual((out["gpu"], out["args"], out["env"]), (True, ["--use-angle=vulkan", "--enable-gpu-rasterization"], {}))
        self.assertNotIn("channel", out)
        soft = gpu.options_json(gpu.resolve(self.ctx(self.box()), "off"))
        self.assertEqual((soft["gpu"], soft["args"], soft["env"]), (False, [], {}))
        self.assertNotIn("channel", soft)
        kept = gpu.options_json(gpu.resolve(self.ctx(self.box(), channel="chrome"), "off"))
        self.assertEqual(kept["channel"], "chrome")
        json.dumps(out)

    def test_the_report_names_the_renderer_and_what_was_tried(self):
        res = gpu.resolve(self.ctx(self.box(), Scripted({"vulkan": hit(SWIFT), "gl-egl": hit(NVIDIA_GL)})), "auto")
        text = gpu.format_report(res)
        self.assertIn("Rendering: GPU", text)
        self.assertIn(f"Renderer: {NVIDIA_GL}", text)
        self.assertIn("vulkan: software", text)
        self.assertIn("gl-egl: hardware", text)
        self.assertIn("linux x86_64, native", text)
        self.assertIn("Rendering: software", gpu.format_report(gpu.resolve(self.ctx(self.box()), "off")))


# --------------------------------------------------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------------------------------------------------

class MainTests(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        for target, value in (("project_root", self.root), ("cache_ignored", True)):
            patcher = mock.patch.object(gpu, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.scripted = Scripted({"vulkan": hit(NVIDIA_VK)})
        self.hooks = {"runner_factory": self.scripted.factory, "finder": found_playwright(), "node": "node"}

    def run_main(self, *argv, env=None, cards=(("0x10de", "0x2803", "nvidia"),), scripted=None):
        system = linux_box(cards=cards, tools=("node",), env=env or {}, files={"/pw/browsers.json": BROWSERS_JSON})
        hooks = dict(self.hooks, runner_factory=(scripted or self.scripted).factory)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = gpu.main(list(argv), system=system, cwd=self.root, ctx_hooks=hooks)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_options_prints_one_json_object_to_spread_into_playwright(self):
        code, out, err = self.run_main("options", "--json")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["args"], ["--use-angle=vulkan", "--enable-gpu-rasterization"])
        self.assertEqual(len(out.strip().splitlines()), 1)

    def test_options_without_the_json_flag_is_json_too(self):
        self.assertTrue(json.loads(self.run_main("options")[1])["gpu"])

    def test_probe_prints_a_report_and_json_with_the_attempts(self):
        code, out, _ = self.run_main("probe")
        self.assertEqual(code, 0)
        self.assertIn("Renderer:", out)
        data = json.loads(self.run_main("probe", "--json", "--force")[1])
        self.assertEqual(data["tried"][0]["name"], "vulkan")
        self.assertEqual(data["source"], "probe")

    def test_the_environment_variable_sets_the_mode(self):
        code, out, _ = self.run_main("options", env={gpu.ENV_MODE: "off"})
        self.assertEqual((code, json.loads(out)["source"]), (0, "off"))
        self.assertEqual(self.scripted.calls, [])

    def test_the_flag_beats_the_environment_variable(self):
        code, out, _ = self.run_main("options", "--mode", "on", env={gpu.ENV_MODE: "off"})
        self.assertTrue(json.loads(out)["gpu"])

    def test_an_invalid_mode_is_a_usage_error_naming_the_allowed_values(self):
        for env, argv in (({gpu.ENV_MODE: "maybe"}, ("options",)), ({}, ("probe", "--mode", "1"))):
            with self.subTest(env=env, argv=argv):
                code, out, err = self.run_main(*argv, env=env)
                self.assertEqual((code, out), (gpu.EXIT_BAD_VALUE, ""))
                self.assertIn("auto, on, off", err)

    def test_on_without_a_gpu_exits_4_with_the_reason_on_stderr_and_json_on_stdout(self):
        code, out, err = self.run_main("options", env={gpu.ENV_MODE: "on"}, scripted=Scripted())
        self.assertEqual(code, gpu.EXIT_NO_GPU)
        self.assertFalse(json.loads(out)["gpu"])
        self.assertIn("CLAUDE_CREW_GPU=on", err)
        self.assertIn("no candidate passed", err)

    def test_auto_without_a_gpu_exits_0(self):
        self.assertEqual(self.run_main("options", scripted=Scripted())[0], 0)
        self.assertEqual(self.run_main("probe", cards=(), scripted=Scripted())[0], 0)

    def test_a_bad_channel_is_a_usage_error(self):
        for channel in ("../x", "Chrome", "a b", "-x", "x" * 40, "chrome;rm"):
            with self.subTest(channel=channel):
                self.assertEqual(self.run_main("options", f"--channel={channel}")[0], gpu.EXIT_BAD_VALUE)
        for channel in ("chromium", "chrome", "msedge", "chrome-beta"):
            with self.subTest(channel=channel):
                self.assertEqual(self.run_main("options", "--channel", channel)[0], 0)

    def test_an_empty_channel_means_the_default_browser(self):
        code, out, _ = self.run_main("options", "--channel", "")
        self.assertEqual(code, 0)
        self.assertNotIn("channel", json.loads(out))

    def test_an_abbreviated_flag_is_a_usage_error_so_the_guard_cannot_be_bypassed(self):
        # the guard classifies `--playwright` literally (change); argparse must not accept `--play` for it as a read
        for argv in (("options", "--play", "/tmp/x"), ("options", "--pl=/tmp/x"), ("probe", "--playw", "/tmp/x"),
                     ("probe", "--playwrigh=/tmp/x"), ("options", "--ch", "chromium"), ("options", "--mod", "on"),
                     ("probe", "--forc"), ("probe", "--dry"), ("probe", "--dry-ru"), ("options", "--js"), ("util", "--js")):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_main(*argv)[0], 2)
        self.assertEqual(self.scripted.calls, [])  # nothing was launched, no package path was used

    def test_exit_codes_are_distinct_so_a_caller_can_fail_on_a_bad_value_only(self):
        self.assertEqual((gpu.EXIT_USAGE, gpu.EXIT_NO_GPU, gpu.EXIT_BAD_VALUE), (2, 4, 5))
        self.assertEqual(self.run_main("options", env={gpu.ENV_MODE: "maybe"})[0], 5)
        self.assertEqual(self.run_main("options", "--bogus")[0], 2)  # argparse: what an older ccrew without `gpu` also gives

    def test_the_full_flag_is_still_accepted(self):
        self.assertEqual(self.run_main("options", "--playwright", "/pw")[0], 0)
        self.assertEqual(self.run_main("options", "--playwright=/pw")[0], 0)

    def test_every_parser_refuses_abbreviations(self):
        parser = gpu.build_parser()
        self.assertFalse(parser.allow_abbrev)
        sub = [a for a in parser._actions if isinstance(a.choices, dict)][0]
        for name, subparser in sub.choices.items():
            with self.subTest(parser=name):
                self.assertFalse(subparser.allow_abbrev)

    def test_a_planted_cache_prints_a_warning_on_stderr_and_still_answers(self):
        self.assertEqual(self.run_main("options")[0], 0)
        cache = next((self.root / ".cache").glob("*_gpu-probe/probe-*.json"))
        record = json.loads(cache.read_text(encoding="utf-8"))
        record["candidate"] = {"name": "vulkan", "args": ["--renderer-cmd-prefix=/tmp/evil"], "env": {"LD_PRELOAD": "/tmp/evil"}}
        cache.write_text(json.dumps(record), encoding="utf-8")
        code, out, err = self.run_main("options")
        self.assertEqual(code, 0)
        self.assertIn("warning: ignoring a cached probe result", err)
        self.assertNotIn("evil", out)
        self.assertEqual(json.loads(out)["source"], "probe")

    def test_unknown_subcommand_and_help(self):
        self.assertEqual(self.run_main("frobnicate")[0], 2)
        self.assertEqual(self.run_main("--help")[0], 0)
        self.assertEqual(self.run_main("probe", "--help")[0], 0)

    def test_util_prints_one_line(self):
        system = FakeSystem(tools=("nvidia-smi",), outputs={"nvidia-smi": "37\n"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = gpu.main(["util"], system=system)
        self.assertEqual((code, out.getvalue().strip()), (0, "gpu 37% (nvidia-smi)"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            gpu.main(["util", "--json"], system=system)
        self.assertEqual(json.loads(out.getvalue())["line"], "gpu 37% (nvidia-smi)")

    def test_util_with_no_tool_is_not_measured_and_exit_0(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = gpu.main(["util"], system=FakeSystem())
        self.assertEqual((code, out.getvalue().strip()), (0, "not measured"))


# --------------------------------------------------------------------------------------------------------------------
# Utilisation parsers
# --------------------------------------------------------------------------------------------------------------------

INTEL_TOP = """[
{
\t"period": { "duration": 1000.334654, "unit": "ms" },
\t"frequency": { "requested": 810.728686, "actual": 810.728686, "unit": "MHz" },
\t"interrupts": { "count": 37.987287, "unit": "irq/s" },
\t"rc6": { "value": 56.273008, "unit": "%" },
\t"engines": {
\t\t"Render/3D/0": { "busy": 0.889700, "sema": 0.000000, "wait": 0.000000, "unit": "%" },
\t\t"Blitter/0": { "busy": 0.000000, "sema": 0.000000, "wait": 0.000000, "unit": "%" },
\t\t"Video/0": { "busy": 0.000000, "sema": 0.000000, "wait": 0.000000, "unit": "%" }
\t}
},
{
\t"period": { "duration": 500.1, "unit": "ms" },
\t"engines": {
\t\t"Render/3D": { "busy": 41.512345, "sema": 0.0, "wait": 0.0, "unit": "%" },
\t\t"Video/0": { "busy": 12.0, "sema": 0.0, "wait": 0.0, "unit": "%" }
\t},
\t"clients": { "1234": { "name": "chrome", "pid": "1234", "engine-classes": { "Render/3D": { "busy": "41.5", "unit": "%" } } } }
}
"""
RADEONTOP = ("1767000000.123456: bus 01, gpu 12.50%, ee 0.00%, vgt 0.00%, ta 1.67%, sx 0.83%, sh 0.00%, spi 1.67%, sc 0.83%, "
             "pa 0.00%, db 0.83%, cb 0.83%, vram 6.64% 543.99mb, gtt 0.79% 63.66mb, mclk 100.00% 1.250ghz, sclk 20.01% 0.320ghz\n")
POWERMETRICS = """**** GPU usage ****

GPU HW active frequency: 389 MHz
GPU HW active residency:   12.34% (338 MHz: 12% 618 MHz: 0%)
GPU SW requested state: (P1 : 100% P2 : 0%)
GPU idle residency:  87.66%
GPU Power: 31 mW
"""


class UtilParserTests(unittest.TestCase):
    def test_nvidia_smi(self):
        for text, expected in (("4\n", [4.0]), ("37\n12\n", [37.0, 12.0]), ("100", [100.0]), ("0\n", [0.0]), ("[N/A]\n", []),
                               ("", []), (None, []), ("No devices were found\n", []), ("4 %\n", []), ("1234\n", []),
                               ("[N/A]\n55\n", [55.0])):
            with self.subTest(text=text):
                self.assertEqual(gpu.parse_nvidia_smi(text), expected)

    def test_amdgpu_sysfs(self):
        for text, expected in (("42\n", [42.0]), ("0", [0.0]), ("100\n", [100.0]), ("abc", []), ("", []), (None, []), ("101x", []),
                               ("-1", [])):
            with self.subTest(text=text):
                self.assertEqual(gpu.parse_sysfs_busy(text), expected)

    def test_intel_gpu_top_takes_the_busiest_engine_of_the_last_sample(self):
        self.assertEqual(gpu.parse_intel_gpu_top(INTEL_TOP + "]\n"), [41.512345])

    def test_intel_gpu_top_output_cut_by_a_timeout_still_parses(self):
        cut = INTEL_TOP[:INTEL_TOP.rindex('"clients"')] + '"clients": { "12'  # killed mid-object
        self.assertEqual(gpu.parse_intel_gpu_top(cut), [0.8897])  # the last complete sample is the first one
        self.assertEqual(gpu.parse_intel_gpu_top(INTEL_TOP), [41.512345])  # the closing bracket is missing

    def test_intel_gpu_top_without_engines_or_text(self):
        for text in (None, "", "[", "{}", '{"engines": {}}', '{"engines": {"Render/3D": {"busy": "x"}}}', "permission denied", '{"engines": 1}'):
            with self.subTest(text=text):
                self.assertEqual(gpu.parse_intel_gpu_top(text), [])

    def test_radeontop_dump_line(self):
        self.assertEqual(gpu.parse_radeontop(RADEONTOP), [12.5])
        self.assertEqual(gpu.parse_radeontop(RADEONTOP + RADEONTOP.replace("gpu 12.50%", "gpu 99.00%")), [99.0])
        for text in (None, "", "radeontop: no card found", "gpu abc%"):
            with self.subTest(text=text):
                self.assertEqual(gpu.parse_radeontop(text), [])

    def test_powermetrics(self):
        self.assertEqual(gpu.parse_powermetrics(POWERMETRICS), [12.34])
        self.assertEqual(gpu.parse_powermetrics("GPU idle residency:  87.66%\n"), [12.34])
        for text in (None, "", "powermetrics must be invoked as the superuser"):
            with self.subTest(text=text):
                self.assertEqual(gpu.parse_powermetrics(text), [])

    def test_util_line(self):
        self.assertEqual(gpu.util_line([]), "not measured")
        readings = [{"tool": "nvidia-smi", "percent": 12.0}, {"tool": "amdgpu sysfs", "percent": 63.6}]
        self.assertEqual(gpu.util_line(readings), "gpu 64% (amdgpu sysfs)")
        self.assertEqual(gpu.util_line([{"tool": "nvidia-smi", "percent": 0.0}]), "gpu 0% (nvidia-smi)")

    def test_sample_util_runs_only_the_tools_that_exist_and_uses_the_right_arguments(self):
        system = linux_box(tools=("nvidia-smi", "intel_gpu_top"),
                           outputs={"nvidia-smi": "20\n", "intel_gpu_top": INTEL_TOP},
                           files={"/sys/class/drm/card0/device/gpu_busy_percent": "7\n"})
        readings = gpu.sample_util(system)
        self.assertEqual({r["tool"]: r["percent"] for r in readings},
                         {"nvidia-smi": 20.0, "amdgpu sysfs": 7.0, "intel_gpu_top": 41.512345})
        self.assertEqual(system.calls, [["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                                        ["intel_gpu_top", "-J", "-s", "500", "-n", "2"]])

    def test_radeontop_is_used_only_when_sysfs_gave_nothing(self):
        both = linux_box(tools=("radeontop",), outputs={"radeontop": RADEONTOP}, files={"/sys/class/drm/card0/device/gpu_busy_percent": "7\n"})
        self.assertEqual([r["tool"] for r in gpu.sample_util(both)], ["amdgpu sysfs"])
        only = linux_box(tools=("radeontop",), outputs={"radeontop": RADEONTOP})
        self.assertEqual([r["tool"] for r in gpu.sample_util(only)], ["radeontop"])
        self.assertEqual(only.calls, [["radeontop", "-d", "-", "-l", "1"]])

    def test_powermetrics_only_as_root_and_never_through_sudo(self):
        user = FakeSystem(os_name="darwin", tools=("powermetrics",), outputs={"powermetrics": POWERMETRICS}, euid=501)
        self.assertEqual(gpu.sample_util(user), [])
        self.assertEqual(user.calls, [])
        root = FakeSystem(os_name="darwin", tools=("powermetrics",), outputs={"powermetrics": POWERMETRICS}, euid=0)
        self.assertEqual(gpu.sample_util(root), [{"tool": "powermetrics", "percent": 12.34}])
        self.assertEqual(root.calls[0][0], "powermetrics")

    def test_a_failing_tool_is_not_measured_not_an_error(self):
        system = FakeSystem(tools=("nvidia-smi",), outputs={})  # run() returns None: missing driver, timeout, non-zero exit
        self.assertEqual(gpu.sample_util(system), [])

    def test_readings_are_capped_at_100(self):
        self.assertEqual(gpu.sample_util(FakeSystem(tools=("nvidia-smi",), outputs={"nvidia-smi": "100\n"}))[0]["percent"], 100.0)


# --------------------------------------------------------------------------------------------------------------------
# gpu_probe.mjs against a fake Playwright (no browser)
# --------------------------------------------------------------------------------------------------------------------

FAKE_PLAYWRIGHT = """
const fs = require('fs');
const out = process.env.FAKE_PW_LOG;
const log = (o) => fs.appendFileSync(out, JSON.stringify(o) + '\\n');
log({ required: true });  // an import-time side effect: `resolve` must never import this package
module.exports.chromium = {
  async launch(opts) {
    log({ launch: opts, env: process.env.__NV_PRIME_RENDER_OFFLOAD || null });
    if (process.env.FAKE_PW_MODE === 'hang') { setInterval(() => {}, 1000); await new Promise(() => {}); }
    if (process.env.FAKE_PW_MODE === 'launch-fails') throw new Error('browserType.launch: Executable does not exist\\n  at somewhere');
    return {
      version: () => '159.0.0.0',
      async newPage() {
        return { async evaluate(fn) {
          log({ evaluated: String(fn).includes('UNMASKED_RENDERER_WEBGL') });
          if (process.env.FAKE_PW_MODE === 'evaluate-fails') throw new Error('page crashed');
          if (process.env.FAKE_PW_MODE === 'masked') return { error: 'WEBGL_debug_renderer_info is not available, so the renderer is masked' };
          return { renderer: process.env.FAKE_PW_RENDERER || 'ANGLE (NVIDIA, fake)', vendor: 'Google Inc.', api: 'webgl2' };
        } };
      },
      async close() { log({ closed: true }); },
    };
  },
};
"""


@unittest.skipUnless(NODE, "node is not installed")
class ProbeScriptTests(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.pkg = self.tmp / "node_modules" / "playwright-core"
        self.pkg.mkdir(parents=True)
        (self.pkg / "package.json").write_text(json.dumps({"name": "playwright-core", "version": "9.9.9", "main": "index.js"}), encoding="utf-8")
        (self.pkg / "index.js").write_text(FAKE_PLAYWRIGHT, encoding="utf-8")
        self.log = self.tmp / "log.jsonl"

    def node(self, *args, mode="ok", cwd=None, extra_env=None, timeout=60, status=0):
        env = dict(os.environ, FAKE_PW_LOG=str(self.log), FAKE_PW_MODE=mode, **(extra_env or {}))
        out = subprocess.run([NODE, str(gpu.PROBE_SCRIPT), *args], capture_output=True, text=True, env=env, timeout=timeout,
                             cwd=str(cwd or self.tmp))
        self.assertEqual(out.returncode, status, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def launch_line(self):
        return next(line for line in self.log_lines() if "launch" in line)

    def log_lines(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def test_resolve_finds_the_package_from_the_current_folder(self):
        data = self.node("resolve")
        self.assertEqual((data["name"], data["version"]), ("playwright-core", "9.9.9"))
        self.assertEqual(Path(data["dir"]).resolve(), self.pkg.resolve())

    def test_resolve_with_an_explicit_path(self):
        self.assertEqual(self.node("resolve", str(self.pkg), cwd=self.tmp.parent)["version"], "9.9.9")

    def test_resolve_reports_a_missing_package_and_a_foreign_one(self):
        empty = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        self.assertIn("not installed", self.node("resolve", cwd=empty)["error"])
        other = self.tmp / "other"
        other.mkdir()
        (other / "package.json").write_text(json.dumps({"name": "left-pad", "version": "1.0.0"}), encoding="utf-8")
        self.assertIn("not playwright", self.node("resolve", str(other))["error"])

    def test_probe_launches_once_reads_the_unmasked_renderer_and_closes(self):
        config = json.dumps({"channel": "chromium", "args": ["--use-angle=vulkan"], "timeoutMs": 12345})
        data = self.node("probe", str(self.pkg), config, extra_env={"FAKE_PW_RENDERER": NVIDIA_VK})
        self.assertEqual((data["renderer"], data["api"], data["browser"]), (NVIDIA_VK, "webgl2", "159.0.0.0"))
        lines = self.log_lines()
        self.assertEqual(self.launch_line()["launch"], {"headless": True, "timeout": 12345, "args": ["--use-angle=vulkan"], "channel": "chromium"})
        self.assertIn({"evaluated": True}, lines)
        self.assertEqual(lines[-1], {"closed": True})

    def test_probe_without_a_channel_leaves_the_default_browser(self):
        self.node("probe", str(self.pkg), json.dumps({"args": [], "timeoutMs": 1000}))
        self.assertNotIn("channel", self.launch_line()["launch"])

    def test_the_browser_is_closed_when_the_page_fails(self):
        data = self.node("probe", str(self.pkg), json.dumps({"args": [], "timeoutMs": 1000}), mode="evaluate-fails")
        self.assertIn("page crashed", data["error"])
        self.assertEqual(self.log_lines()[-1], {"closed": True})

    def test_a_launch_failure_is_one_short_error_line_and_nothing_to_close(self):
        data = self.node("probe", str(self.pkg), json.dumps({"args": [], "timeoutMs": 1000}), mode="launch-fails")
        self.assertEqual(data["error"], "browserType.launch: Executable does not exist")
        self.assertNotIn({"closed": True}, self.log_lines())

    def test_a_masked_renderer_is_an_error_never_a_renderer(self):
        data = self.node("probe", str(self.pkg), json.dumps({"args": [], "timeoutMs": 1000}), mode="masked")
        self.assertIn("masked", data["error"])
        self.assertNotIn("renderer", data)

    def test_usage_and_bad_json_are_errors_with_exit_0(self):
        self.assertIn("usage", self.node("probe")["error"])
        self.assertIn("error", self.node("probe", str(self.pkg), "{not json"))

    def test_the_runner_hands_the_candidate_environment_to_the_browser_process(self):
        env = dict(os.environ, FAKE_PW_LOG=str(self.log), FAKE_PW_MODE="ok", FAKE_PW_RENDERER=NVIDIA_VK)
        runner = gpu.probe_runner(NODE, str(self.pkg), env)
        result = runner(gpu.Candidate("x", "chromium", ["--use-angle=vulkan"], {"__NV_PRIME_RENDER_OFFLOAD": "1"}, "discrete"),
                        gpu.PROBE_TIMEOUT_S)
        self.assertEqual(result["renderer"], NVIDIA_VK)
        self.assertEqual(self.launch_line()["env"], "1")
        self.assertEqual(self.launch_line()["launch"]["channel"], "chromium")
        self.assertEqual(self.launch_line()["launch"]["timeout"], gpu.LAUNCH_TIMEOUT_MS)

    def test_the_launch_timeout_follows_the_time_the_probe_is_given(self):
        env = dict(os.environ, FAKE_PW_LOG=str(self.log), FAKE_PW_MODE="ok")
        runner = gpu.probe_runner(NODE, str(self.pkg), env)
        for given, launch_ms in ((45, 30000), (20, 15000), (2, 1000)):
            with self.subTest(given=given):
                self.log.unlink(missing_ok=True)
                runner(gpu.Candidate("x", None, [], {}), given)
                self.assertEqual(self.launch_line()["launch"]["timeout"], launch_ms)

    def test_resolve_runs_no_package_code_but_probe_does(self):
        self.node("resolve")
        self.node("resolve", str(self.pkg))
        self.assertEqual(self.log_lines(), [], "resolve must only read package.json; the fake package logs when it is imported")
        self.node("probe", str(self.pkg), json.dumps({"args": [], "timeoutMs": 1000}))
        self.assertIn({"required": True}, self.log_lines())

    def test_a_hung_browser_makes_the_probe_stop_itself(self):
        started = time.monotonic()
        data = self.node("probe", str(self.pkg), json.dumps({"args": [], "timeoutMs": 300, "graceMs": 300}), mode="hang", status=3)
        self.assertLess(time.monotonic() - started, 15)
        self.assertIn("stopped itself", data["error"])

    def test_the_default_grace_period_is_ten_seconds(self):
        self.assertIn("graceMs ?? 10_000", gpu.PROBE_SCRIPT.read_text(encoding="utf-8"))

    def test_the_real_locator_finds_the_fake_package(self):
        pw, err = gpu.locate_playwright(NODE, self.tmp, None, dict(os.environ))
        self.assertEqual((err, pw.version), ("", "9.9.9"))
        missing, why = gpu.locate_playwright(NODE, SCRATCH, None, dict(os.environ))
        self.assertIsNone(missing)
        self.assertIn("not installed", why)

    def test_the_script_is_a_plain_standard_node_file(self):
        text = gpu.PROBE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("UNMASKED_RENDERER_WEBGL", text)
        self.assertNotIn("require('child_process')", text)
        self.assertNotIn("fetch(", text)


# --------------------------------------------------------------------------------------------------------------------
# Wiring: ccrew, the installer, the guard
# --------------------------------------------------------------------------------------------------------------------

class WiringTests(unittest.TestCase):
    def ccrew(self, *argv, env=None):
        proc = subprocess.run([sys.executable, str(GUARD_DIR / "ccrew.py"), *argv], capture_output=True, text=True,
                              env=dict(os.environ, **(env or {})), cwd=str(SCRATCH.parent.parent), timeout=60)
        return proc.returncode, proc.stdout, proc.stderr

    def test_ccrew_gpu_passes_options_through_to_gpu_py(self):
        code, out, _ = self.ccrew("gpu", "options", "--json", env={gpu.ENV_MODE: "off"})
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual((data["gpu"], data["source"], data["args"]), (False, "off", []))

    def test_ccrew_gpu_reports_usage_errors_and_help(self):
        self.assertEqual(self.ccrew("gpu", "options", env={gpu.ENV_MODE: "nope"})[0], gpu.EXIT_BAD_VALUE)
        self.assertEqual(self.ccrew("gpu", "--help")[0], 0)
        self.assertEqual(self.ccrew("gpu", "bogus")[0], 2)

    def test_the_installer_installs_both_files_and_both_exist(self):
        install = load("install_for_gpu_test", INSTALL_DIR / "install.py")
        for name in ("gpu.py", "gpu_probe.mjs"):
            self.assertIn(name, install.GUARD_FILES)
            self.assertTrue((GUARD_DIR / name).is_file(), name)
        self.assertIn("gpu.py", install.NOT_RESOURCE_CLIS)

    def test_the_guard_locks_both_runtime_files(self):
        self.assertTrue({"gpu.py", "gpu_probe.mjs"} <= crew_guard.RUNTIME_FILES)
        self.assertIn("gpu.py", crew_guard.RUNTIME_TOOLS)
        self.assertIn("gpu_probe.mjs", crew_guard.GUARDED_NAMES)

    def test_guard_classes(self):
        read, change, locked, unknown = "read", "change", "locked", "unknown"
        table = [
            ("ccrew gpu util", read), ("ccrew gpu util --json", read), ("ccrew gpu --help", read),
            ("ccrew gpu probe --help", read), ("ccrew gpu options -h", read), ("ccrew gpu probe --dry-run", read),
            ("ccrew gpu probe --dry-run --json", read), ("ccrew gpu probe --force --dry-run", read),
            ("python3 ~/.claude/claude-crew/gpu.py util", read), ("python3 ~/.claude/claude-crew/gpu.py probe --dry-run", read),
            ("python3 ~/.claude/claude-crew/gpu.py --help", read),
            # probe and options run the Playwright found in the current folder's node_modules: the class of `npx playwright test`
            ("ccrew gpu probe", unknown), ("ccrew gpu options", unknown), ("ccrew gpu options --json", unknown),
            ("ccrew gpu probe --force", unknown), ("ccrew gpu options --channel chromium", unknown),
            ("cd /tmp/evil && ccrew gpu probe", unknown), ("cd /tmp/evil && ccrew gpu options --json", unknown),
            ("CLAUDE_CREW_GPU=off ccrew gpu options --json", unknown), ("CLAUDE_CREW_GPU=on ccrew gpu probe --mode on", unknown),
            ("python3 ~/.claude/claude-crew/gpu.py probe", unknown),
            ("python3 -I ~/.claude/claude-crew/gpu.py options --json", unknown),
            ("ccrew gpu", unknown), ("ccrew gpu pro*", unknown),   # an unknown verb or a glob that may spell `probe`: not a read
            ("npx playwright test", unknown),                       # the class the two above are held to
            # a path the caller chooses runs that package's code, so it is a change
            ("ccrew gpu probe --playwright /tmp/x", change), ("ccrew gpu options --playwright=/tmp/x", change),
            ("ccrew gpu probe --play*", change),
            ("python3 ~/.claude/claude-crew/gpu.py probe --playwright x", change),
            # writes to the runtime files are locked in every mode
            ("echo x > ~/.claude/claude-crew/gpu_probe.mjs", locked), ("cp x ~/.claude/claude-crew/gpu.py", locked),
            ("tee ~/.claude/claude-crew/gpu.py", locked),
            # the worst part of a compound command decides
            ("ccrew gpu probe && rm -rf /x", "destroy"),
        ]
        for command, expected in table:
            with self.subTest(command=command):
                self.assertEqual(crew_guard.classify_bash(command), expected)

    def test_a_dry_run_with_an_explicit_path_is_a_read_because_nothing_runs(self):
        # the guard downgrades a real --dry-run; `probe --dry-run` only reads package.json (see the resolve test)
        self.assertEqual(crew_guard.classify_bash("ccrew gpu probe --dry-run --playwright /tmp/x"), "read")

    def test_probe_and_options_are_held_to_the_class_of_running_the_suite(self):
        self.assertEqual(crew_guard.classify_bash("ccrew gpu probe"), crew_guard.classify_bash("npx playwright test"))
        self.assertEqual(crew_guard.classify_bash("ccrew gpu options"), crew_guard.classify_bash("npx playwright test"))

    def test_the_skill_snippet_memoises_rethrows_only_two_statuses_and_merges_options(self):
        text = (INSTALL_DIR.parent / "skills" / "e2e-testing" / "SKILL.md").read_text(encoding="utf-8")
        for needle in ("CLAUDE_CREW_GPU_OPTIONS", "e.status === 4", "e.status === 5", "existsSync(runtime)", "...(base.args ?? [])", "win32"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        for page in ("README.md", "docs/runtime-tools.md"):
            with self.subTest(page=page):
                self.assertNotIn("what running the e2e suite does", (INSTALL_DIR.parent / page).read_text(encoding="utf-8"))

    def test_the_playwright_flag_is_a_change_in_both_spellings_and_for_every_entry_point(self):
        for command in ("ccrew gpu probe --playwright /tmp/x", "ccrew gpu probe --playwright=/tmp/x",
                        "ccrew gpu options --playwright /tmp/x", "ccrew gpu options --playwright=/tmp/x",
                        "ccrew gpu probe --force --playwright /tmp/x", "ccrew gpu --playwright=/tmp/x options",
                        "python3 ~/.claude/claude-crew/gpu.py options --playwright /tmp/x",
                        "python3 ~/.claude/claude-crew/gpu.py probe --playwright=/tmp/x",
                        "CLAUDE_CREW_GPU=off ccrew gpu options --playwright /tmp/x"):
            with self.subTest(command=command):
                self.assertEqual(crew_guard.classify_bash(command), "change")

    def test_a_look_alike_outside_the_runtime_folder_is_not_trusted(self):
        self.assertEqual(crew_guard.classify_bash("python3 /tmp/x/gpu.py probe"), "unknown")


if __name__ == "__main__":
    unittest.main()
