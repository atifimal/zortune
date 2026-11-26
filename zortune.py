"""
ZorTune - Windows için basit gerçek zamanlı ses değiştirici.

Mikrofon -> efekt -> VB-Cable ("CABLE Input"). Oyunda/Discord'da mikrofon olarak
"CABLE Output" seçilir. Windows ses ayarlarına ve varsayılan cihazlara dokunulmaz.

Kullanım:
    python zortune.py           # normal çalıştırma
    python zortune.py --setup   # cihazları yeniden seç
"""

import json
import math
import os
import sys
import threading
import time
import winsound

import keyboard
import numpy as np
import pystray
import sounddevice as sd
from pedalboard import Delay
from PIL import Image, ImageDraw, ImageFont

# config.json, exe olarak paketlense de exe'nin yanında dursun
APP_DIR = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

DEFAULT_CONFIG = {
    "input_device": None,    # cihaz adları (index değil; index'ler değişebiliyor)
    "output_device": None,
    "monitor_device": None,  # None = Windows'un varsayılan çıkışı (sadece kullanılır, değiştirilmez)
    "samplerate": 48000,
    "blocksize": 256,        # 256 örnek @ 48 kHz = 5.3 ms
    "beep": True,
    "hotkeys": {
        "clean": "f1",
        "deep": "f2",
        "high": "f3",
        "robot": "f4",
        "echo": "f5",
        "level_down": "f6",
        "level_up": "f7",
        "monitor": "f8",
    },
    # Efektlerin başlangıç ton seviyeleri
    "levels": {"deep": -4, "high": 4, "robot": 60, "echo": 0.25},
}

# Efekt tanımları: görünen ad, seviye aralığı, adım, birim, tepsi rengi
EFFECTS = {
    "clean": {"name": "Temiz ses", "color": (128, 128, 128)},
    "deep":  {"name": "Kalın ses", "min": -12, "max": -1, "step": 1, "unit": "yarım ton", "color": (40, 90, 220)},
    "high":  {"name": "İnce ses", "min": 1, "max": 12, "step": 1, "unit": "yarım ton", "color": (220, 60, 160)},
    "robot": {"name": "Robot", "min": 20, "max": 200, "step": 10, "unit": "Hz", "color": (40, 170, 70)},
    "echo":  {"name": "Yankı", "min": 0.05, "max": 0.8, "step": 0.05, "unit": "sn", "color": (230, 140, 30)},
}
BEEP_FREQ = {"clean": 500, "deep": 350, "high": 900, "robot": 650, "echo": 750}
BEEP_OFF = 300
# Açık efektler bu sırayla uygulanır: önce ton, sonra robot, en son yankı (yankı efektli sesi tekrarlar)
CHAIN = ("deep", "high", "robot", "echo")
# Kalın ve ince ses birbirini iptal eder: biri açılınca diğeri kapanır
EXCLUSIVE = {"deep": "high", "high": "deep"}


def format_level(effect, level):
    value = f"{level:.2f}" if effect == "echo" else f"{level:+.0f}" if effect in ("deep", "high") else f"{level:.0f}"
    return f"{value} {EFFECTS[effect]['unit']}"


# --------------------------------------------------------------------------- #
# Yapılandırma ve cihaz seçimi
# --------------------------------------------------------------------------- #

def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # derin kopya
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                user = json.load(f)
            for key, value in user.items():
                if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                    cfg[key].update(value)  # eksik kısayol/seviye anahtarları varsayılandan gelir
                else:
                    cfg[key] = value
        except (OSError, ValueError) as e:
            print(f"[Uyarı] config.json okunamadı ({e}), varsayılanlar kullanılıyor.")
    return cfg


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


def wasapi_index():
    """WASAPI host API'sinin index'i (yoksa None)."""
    for i, api in enumerate(sd.query_hostapis()):
        if "WASAPI" in api["name"]:
            return i
    return None


def list_devices(kind):
    """kind: 'input' / 'output'. Mümkünse yalnızca WASAPI cihazlarını döndürür."""
    key = "max_input_channels" if kind == "input" else "max_output_channels"
    api = wasapi_index()
    devices = [(i, d) for i, d in enumerate(sd.query_devices()) if d[key] > 0]
    wasapi = [(i, d) for i, d in devices if d["hostapi"] == api]
    return wasapi or devices


def find_device(name, kind):
    """Kaydedilmiş cihaz adını güncel index'e çevirir."""
    if not name:
        return None
    for i, d in list_devices(kind):
        if d["name"] == name:
            return i
    return None


def ask_device(kind, title, hint=None, allow_default=False):
    devices = list_devices(kind)
    print(f"\n=== {title} ===")
    suggested = None
    for n, (_, d) in enumerate(devices):
        mark = ""
        if hint and hint.lower() in d["name"].lower() and suggested is None:
            suggested, mark = n, "   <-- önerilen"
        print(f"  [{n}] {d['name']}{mark}")
    prompt = "Numara seçin"
    if suggested is not None:
        prompt += f" (Enter = {suggested})"
    elif allow_default:
        prompt += " (Enter = Windows varsayılan çıkışı)"
    while True:
        answer = input(prompt + ": ").strip()
        if answer == "":
            if suggested is not None:
                return devices[suggested][1]["name"]
            if allow_default:
                return None
        elif answer.isdigit() and int(answer) < len(devices):
            return devices[int(answer)][1]["name"]
        print("Geçersiz seçim.")


def setup_devices(cfg):
    cfg["input_device"] = ask_device("input", "GİRİŞ: Mikrofonunuz", hint=None)
    cfg["output_device"] = ask_device("output", "ÇIKIŞ: Sanal mikrofon", hint="CABLE Input")
    cfg["monitor_device"] = ask_device("output", "MONITOR: Kendi sesinizi duyacağınız kulaklık",
                                       allow_default=True)
    save_config(cfg)
    print(f"\nSeçimler kaydedildi: {CONFIG_PATH}\n")


# --------------------------------------------------------------------------- #
# Efektler (her biri mono float32 blok alır, aynı uzunlukta blok döndürür)
# --------------------------------------------------------------------------- #

class PitchShifter:
    """
    Düşük gecikmeli pitch kaydırıcı: değişken gecikme hattı + iki çapraz geçişli okuma kafası.
    Rubber Band (pedalboard.PitchShift) daha temiz ama 50 ms'nin üzerinde gecikme ekliyor;
    bu yöntem ortalama ~pencere/2 (15 ms) gecikme ile çalışır ve tamamen numpy ile vektörel.
    """

    def __init__(self, samplerate, window_ms=30):
        self.window = int(samplerate * window_ms / 1000)
        self.size = 1 << 15  # halka tampon (pencere + en büyük bloktan büyük olmalı)
        self.reset()

    def reset(self):
        self.buf = np.zeros(self.size, dtype=np.float32)
        self.written = 0   # toplam yazılan örnek sayısı
        self.phase = 0.0

    def process(self, x, semitones):
        n = len(x)
        ratio = 2.0 ** (semitones / 12.0)
        pos = self.written + np.arange(n)
        self.buf[pos % self.size] = x
        self.written += n

        # Faz 0..1 arasında döner; gecikme = faz * pencere. Gecikmenin değişim hızı (1 - ratio)
        # okuma kafasının hızını 'ratio' yapar -> pitch 'ratio' katına çıkar.
        phases = (self.phase + (1.0 - ratio) / self.window * np.arange(1, n + 1)) % 1.0
        self.phase = float(phases[-1])

        out = np.zeros(n, dtype=np.float32)
        for offset in (0.0, 0.5):  # yarım pencere kaydırılmış iki kafa
            p = (phases + offset) % 1.0
            read = pos - (1.0 + p * self.window)  # en az 1 örnek gecikme
            i0 = np.floor(read).astype(np.int64)
            frac = (read - i0).astype(np.float32)
            a = self.buf[i0 % self.size]
            b = self.buf[(i0 + 1) % self.size]
            gain = np.sin(np.pi * p).astype(np.float32) ** 2  # sin² + cos² = 1 -> sabit seviye
            out += (a + (b - a) * frac) * gain
        return out


class Robot:
    """Halka modülasyonu (ring modulation): klasik metalik robot sesi."""

    def __init__(self, samplerate):
        self.sr = samplerate
        self.reset()

    def reset(self):
        self.phase = 0.0

    def process(self, x, freq):
        inc = 2.0 * math.pi * freq / self.sr
        ph = self.phase + inc * np.arange(1, len(x) + 1)
        self.phase = float(ph[-1] % (2.0 * math.pi))
        return (x * np.sin(ph).astype(np.float32)) * 1.5  # ring mod sesi kısar, biraz telafi


class Echo:
    """pedalboard.Delay ile yankı; seviye = gecikme süresi (sn)."""

    def __init__(self, samplerate):
        self.sr = samplerate
        self.delay = Delay(delay_seconds=0.25, feedback=0.4, mix=0.35)

    def reset(self):
        self.delay.reset()

    def process(self, x, seconds):
        if abs(self.delay.delay_seconds - seconds) > 1e-6:
            self.delay.delay_seconds = seconds
        # reset=False: akış modu, bloklar arasında yankı kuyruğu korunur
        return self.delay.process(x.reshape(1, -1), self.sr, reset=False)[0]


# --------------------------------------------------------------------------- #
# Akışlar arası tampon
# --------------------------------------------------------------------------- #

class Fifo:
    """
    Giriş ve çıkış farklı cihazlar (farklı saatler) olduğu için aralarında küçük bir tampon.
    Taşmada en eski veriyi atar, eksik veride sessizlik verir -> asla çökmez, gecikme sınırlı kalır.
    """

    def __init__(self, prefill, capacity):
        self.prefill = prefill    # okumaya başlamadan önce biriktirilecek örnek
        self.cap = capacity       # bunun üstü atılır (maksimum gecikme)
        self.data = np.zeros(capacity, dtype=np.float32)
        self.lock = threading.Lock()
        self.clear()

    def clear(self):
        self.r = 0
        self.count = 0
        self.started = False

    def write(self, x):
        with self.lock:
            n = len(x)
            if n >= self.cap:
                x, n = x[-self.cap:], self.cap
            overflow = self.count + n - self.cap
            if overflow > 0:  # taşma: en eskiyi at
                self.r = (self.r + overflow) % self.cap
                self.count -= overflow
            w = (self.r + self.count) % self.cap
            first = min(n, self.cap - w)
            self.data[w:w + first] = x[:first]
            self.data[:n - first] = x[first:]
            self.count += n

    def read(self, n):
        out = np.zeros(n, dtype=np.float32)
        with self.lock:
            if not self.started:
                if self.count < self.prefill:
                    return out
                self.started = True
            k = min(n, self.count)
            first = min(k, self.cap - self.r)
            out[:first] = self.data[self.r:self.r + first]
            out[first:k] = self.data[:k - first]
            self.r = (self.r + k) % self.cap
            self.count -= k
            if k < n:  # eksik veri: kalan sessiz, tamponu yeniden doldur
                self.started = False
        return out


# --------------------------------------------------------------------------- #
# Ses motoru
# --------------------------------------------------------------------------- #

class Engine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.sr = int(cfg["samplerate"])
        self.block = int(cfg["blocksize"])

        # Hotkey thread'i yalnızca bu değerleri değiştirir; ses thread'i okur.
        # active: CHAIN sırasında açık efektler; her değişiklikte yeni tuple atanır (atomik).
        self.active = ()
        self.levels = {k: float(v) for k, v in cfg["levels"].items()}
        self.monitor = False

        self.fx = {
            "deep": PitchShifter(self.sr),
            "high": PitchShifter(self.sr),
            "robot": Robot(self.sr),
            "echo": Echo(self.sr),
        }
        self._last_active = frozenset()
        self.info = []  # başlangıç bilgisi (cihazlar, gecikme); ekran panelinde gösterilir
        self.dsp_errors = 0

        self.out_fifo = Fifo(prefill=self.block * 2, capacity=self.block * 8)
        self.mon_fifo = Fifo(prefill=self.block * 2, capacity=self.block * 8)
        self.streams = []
        self.monitor_stream = None

    def _extra(self, device):
        # WASAPI'de auto_convert: cihazın Windows'ta ayarlı örnek hızına dokunmadan 48 kHz kullanabiliriz
        if sd.query_devices(device)["hostapi"] == wasapi_index():
            return sd.WasapiSettings(auto_convert=True)
        return None

    def _open_output(self, device, fifo):
        channels = min(2, sd.query_devices(device)["max_output_channels"])

        def callback(outdata, frames, time_info, status):
            outdata[:] = fifo.read(frames)[:, None]  # mono -> tüm kanallar

        return sd.OutputStream(device=device, samplerate=self.sr, blocksize=self.block,
                               channels=channels, dtype="float32", latency="low",
                               extra_settings=self._extra(device), callback=callback)

    def _input_callback(self, indata, frames, time_info, status):
        x = indata.mean(axis=1) if indata.shape[1] > 1 else indata[:, 0].copy()
        active = self.active
        try:
            current = frozenset(active)
            if current != self._last_active:  # yeni açılan efektlerin eski durum/kuyruğunu temizle
                for e in current - self._last_active:
                    self.fx[e].reset()
                self._last_active = current
            for e in active:
                x = self.fx[e].process(x, self.levels[e])
            x = np.clip(x, -1.0, 1.0).astype(np.float32, copy=False)
        except Exception:
            self.dsp_errors += 1  # efekt hata verirse temiz sesle devam et, akış kopmasın
        self.out_fifo.write(x)
        if self.monitor:
            self.mon_fifo.write(x)

    def set_active(self, effects):
        self.active = tuple(e for e in CHAIN if e in effects)

    def start(self):
        cfg = self.cfg
        in_dev = find_device(cfg["input_device"], "input")
        out_dev = find_device(cfg["output_device"], "output")
        if in_dev is None or out_dev is None:
            raise RuntimeError("Kayıtlı giriş/çıkış cihazı bulunamadı. 'python zortune.py --setup' çalıştırın.")

        in_ch = min(2, sd.query_devices(in_dev)["max_input_channels"])
        self.streams.append(self._open_output(out_dev, self.out_fifo))
        self.streams.append(sd.InputStream(device=in_dev, samplerate=self.sr, blocksize=self.block,
                                           channels=in_ch, dtype="float32", latency="low",
                                           extra_settings=self._extra(in_dev),
                                           callback=self._input_callback))
        for s in self.streams:
            s.start()

        lat_ms = sum(s.latency * 1000 for s in self.streams) + self.out_fifo.prefill / self.sr * 1000
        self.info = [
            f"Giriş  : {cfg['input_device']}",
            f"Çıkış  : {cfg['output_device']}",
            f"Gecikme: ~{lat_ms:.0f} ms (kalın/ince seste +~15 ms)",
        ]

    def set_monitor(self, on):
        """
        Monitor akışını açar/kapatır. Ana akışı etkilemez; hata olursa sadece monitor kapalı kalır.
        Hata mesajını (yoksa None) döndürür.
        """
        if on and self.monitor_stream is None:
            name = self.cfg["monitor_device"]
            dev = find_device(name, "output") if name else sd.default.device[1]
            if dev is None or dev < 0:
                return "Monitor cihazı bulunamadı."
            try:
                self.mon_fifo.clear()
                self.monitor_stream = self._open_output(dev, self.mon_fifo)
                self.monitor_stream.start()
            except Exception as e:
                self.monitor_stream = None
                return f"Monitor açılamadı: {e}"
        self.monitor = on
        if not on and self.monitor_stream is not None:
            self._close(self.monitor_stream)
            self.monitor_stream = None
        return None

    @staticmethod
    def _close(stream):
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass

    def stop(self):
        self.monitor = False
        for s in [self.monitor_stream] + self.streams[::-1]:
            if s is not None:
                self._close(s)
        self.streams.clear()
        self.monitor_stream = None


# --------------------------------------------------------------------------- #
# Uygulama: kısayollar + tepsi simgesi
# --------------------------------------------------------------------------- #

def make_icon(active, selected):
    """Tek efekt: onun rengi ve baş harfi. Birden fazla: seçili efektin rengi ve açık efekt sayısı."""
    effect = selected if active else "clean"
    letter = EFFECTS[effect]["name"][0] if len(active) <= 1 else str(len(active))
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((2, 2, 62, 62), fill=EFFECTS[effect]["color"])
    try:
        font = ImageFont.truetype("arialbd.ttf", 38)
    except OSError:
        font = ImageFont.load_default()
    draw.text((32, 33), letter, fill="white", font=font, anchor="mm")
    return img


def enable_ansi():
    """Windows konsolunda ANSI renk/imleç kodlarını açar (Windows 10+)."""
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        pass


GREEN, DIM, RESET = "\x1b[92m", "\x1b[90m", "\x1b[0m"
CLEAR_LINE, CLEAR_BELOW, HOME = "\x1b[K", "\x1b[J", "\x1b[H"
HIDE_CURSOR, SHOW_CURSOR, CLEAR_SCREEN = "\x1b[?25l", "\x1b[?25h", "\x1b[2J"


class App:
    def __init__(self, cfg):
        self.cfg = cfg
        self.engine = Engine(cfg)
        self.quit_event = threading.Event()
        self.icon = None
        self.lock = threading.RLock()  # kısayol, tepsi ve ana thread aynı durumu/ekranı kullanır
        self.on_order = []     # açık efektler, açılma sırasıyla; sonuncusu F6/F7 ile ayarlanır
        self.status = ""       # panelin altındaki tek satırlık mesaj
        self.warnings = []     # kaydedilemeyen kısayollar vb.
        self.panel_active = False

    @property
    def selected(self):
        return self.on_order[-1] if self.on_order else None

    # --- durum metni ---
    def describe(self):
        if not self.on_order:
            return EFFECTS["clean"]["name"]
        return " + ".join(f"{EFFECTS[e]['name']} ({format_level(e, self.engine.levels[e])})"
                          for e in self.engine.active)

    # --- sabit konsol paneli ---
    def render(self):
        if not self.panel_active:
            return
        hk = self.cfg["hotkeys"]
        key = lambda action: (hk.get(action) or "-").upper()

        def row(keys, label, detail, on, mark=""):
            text = f"   {keys:<9} {label:<14} {detail:<16}{mark}"
            return f"{GREEN}{text}{RESET}" if on else text

        lines = [" ZorTune - gerçek zamanlı ses değiştirici", ""]
        lines += ["   " + line for line in self.engine.info]
        lines += ["", f" Kısayollar   {DIM}(yeşil = açık){RESET}"]
        lines.append(row(key("clean"), "Temiz ses", "hepsini kapatır", not self.on_order))
        for e in ("deep", "high", "robot", "echo"):
            mark = f"<- {key('level_down')}/{key('level_up')}" if e == self.selected else ""
            lines.append(row(key(e), EFFECTS[e]["name"], format_level(e, self.engine.levels[e]),
                             e in self.on_order, mark))
        sel = self.selected
        level = (f"{EFFECTS[sel]['name']}: {format_level(sel, self.engine.levels[sel])}" if sel
                 else f"{DIM}önce bir efekt açın{RESET}")
        lines.append(row(f"{key('level_down')}/{key('level_up')}", "Seviye -/+", "", False) + level)
        lines.append(row(key("monitor"), "Monitor", "açık" if self.engine.monitor else "kapalı",
                         self.engine.monitor))
        lines.append("")
        lines += [f" {DIM}[Uyarı] {w}{RESET}" for w in self.warnings]
        lines.append(f" {self.status}")
        lines.append(f" {DIM}Çıkmak için: tepsi simgesi > sağ tık > Çıkış, veya bu pencerede Ctrl+C{RESET}")
        sys.stdout.write(HOME + "".join(line + CLEAR_LINE + "\n" for line in lines) + CLEAR_BELOW)
        sys.stdout.flush()

    def refresh(self, beep=None):
        with self.lock:
            self.render()
            if self.icon is not None:
                try:
                    self.icon.icon = make_icon(self.on_order, self.selected)
                    self.icon.title = ("ZorTune - " + self.describe())[:127]  # Windows tooltip sınırı
                    self.icon.update_menu()
                except Exception:
                    pass
        if beep and self.cfg["beep"]:
            # winsound.Beep bloklar; hotkey thread'ini tutmamak için ayrı thread
            threading.Thread(target=winsound.Beep, args=(beep, 70), daemon=True).start()

    # --- kısayol işlemleri (keyboard thread'inde çalışır, hızlı olmalı) ---
    def clear_effects(self):
        with self.lock:
            if not self.on_order:
                return
            self.on_order.clear()
            self.engine.set_active(self.on_order)
            self.status = ""
        self.refresh(BEEP_FREQ["clean"])

    def toggle_effect(self, effect):
        with self.lock:
            if effect in self.on_order:
                self.on_order.remove(effect)
                beep = BEEP_OFF
            else:
                other = EXCLUSIVE.get(effect)
                if other in self.on_order:
                    self.on_order.remove(other)
                self.on_order.append(effect)
                beep = BEEP_FREQ[effect]
            self.engine.set_active(self.on_order)
            self.status = ""
        self.refresh(beep)

    def change_level(self, direction):
        with self.lock:
            e = self.selected
            if e is None:
                self.status = "Ayarlanacak efekt yok: önce F2-F5 ile bir efekt açın."
                beep = None
            else:
                spec = EFFECTS[e]
                new = self.engine.levels[e] + direction * spec["step"]
                self.engine.levels[e] = round(min(spec["max"], max(spec["min"], new)), 3)
                self.status = ""
                beep = 1000 if direction > 0 else 400
        self.refresh(beep)

    def toggle_monitor(self):
        with self.lock:
            error = self.engine.set_monitor(not self.engine.monitor)
            self.status = error or ""
        self.refresh(1200 if self.engine.monitor else BEEP_OFF)

    @staticmethod
    def _once_per_press(hotkey, func):
        """
        Aç/kapa tuşu basılı tutulunca Windows'un otomatik tekrarı efekti yanıp söndürmesin:
        bir basış = bir tetik. Kısayolun son tuşu bırakılınca tekrar tetiklenebilir olur.
        """
        scan_codes = {sc for key in keyboard.parse_hotkey(hotkey)[-1] for sc in key}
        held = threading.Event()

        def on_press():
            if not held.is_set():
                held.set()
                func()

        def on_event(event):
            if event.event_type == keyboard.KEY_UP and event.scan_code in scan_codes:
                held.clear()

        keyboard.hook(on_event)
        return on_press

    def register_hotkeys(self):
        hk = self.cfg["hotkeys"]
        actions = {
            "clean": (self.clear_effects, True),
            "deep": (lambda: self.toggle_effect("deep"), True),
            "high": (lambda: self.toggle_effect("high"), True),
            "robot": (lambda: self.toggle_effect("robot"), True),
            "echo": (lambda: self.toggle_effect("echo"), True),
            "level_down": (lambda: self.change_level(-1), False),  # basılı tutunca tekrar etsin
            "level_up": (lambda: self.change_level(+1), False),
            "monitor": (self.toggle_monitor, True),
        }
        for action, (func, once) in actions.items():
            key = hk.get(action)
            if not key:
                continue
            try:
                if once:
                    func = self._once_per_press(key, func)
                # suppress=False: tuş oyuna da iletilir.
                # Not: trigger_on_release=True kullanılamaz; keyboard 0.13.5'te tek tuşlu kısayollarda
                # bırakma olayı eşleşmediği için hiç tetiklenmiyor.
                keyboard.add_hotkey(key, func, suppress=False)
            except (ValueError, ImportError) as e:
                self.warnings.append(f"'{key}' kısayolu ({action}) kaydedilemedi: {e}")

    # --- tepsi ---
    def run_tray(self):
        menu = pystray.Menu(
            pystray.MenuItem(lambda item: "Aktif: " + self.describe(), None, enabled=False),
            pystray.MenuItem("Monitor", lambda: self.toggle_monitor(),
                             checked=lambda item: self.engine.monitor),
            pystray.MenuItem("Çıkış", lambda: self.quit_event.set()),
        )
        self.icon = pystray.Icon("ZorTune", make_icon([], None), "ZorTune - Temiz ses", menu)
        self.icon.run()

    def run(self):
        self.engine.start()
        self.register_hotkeys()

        enable_ansi()
        sys.stdout.write(CLEAR_SCREEN + HIDE_CURSOR)
        self.panel_active = True
        self.refresh()

        # Tepsi kendi thread'inde; ana thread yalnızca çıkışı bekler (Ctrl+C'ye cevap verebilsin diye)
        threading.Thread(target=self.run_tray, daemon=True).start()
        try:
            while not self.quit_event.wait(0.5):
                pass
        except KeyboardInterrupt:
            pass
        finally:
            self.shutdown()

    def shutdown(self):
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        with self.lock:
            self.panel_active = False
            sys.stdout.write(SHOW_CURSOR)
        print("\nKapatılıyor...")
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
        self.engine.stop()  # ses cihazlarını serbest bırak
        if self.engine.dsp_errors:
            print(f"(Efekt işlenirken {self.engine.dsp_errors} blokta hata oldu, temiz sesle devam edildi.)")


def main():
    try:  # konsol kodlaması bir karakteri desteklemezse çökmek yerine '?' yazsın
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    cfg = load_config()
    if "--setup" in sys.argv or not cfg["input_device"] or not cfg["output_device"]:
        setup_devices(cfg)

    app = App(cfg)
    try:
        app.run()
    except Exception as e:
        print(f"\n[HATA] {e}")
        app.engine.stop()
        input("Kapatmak için Enter'a basın...")
        sys.exit(1)


if __name__ == "__main__":
    main()
