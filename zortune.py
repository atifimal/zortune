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

        # Hotkey thread'i yalnızca bu iki değeri değiştirir; ses thread'i okur.
        self.effect = "clean"
        self.levels = {k: float(v) for k, v in cfg["levels"].items()}
        self.monitor = False

        self.fx = {
            "deep": PitchShifter(self.sr),
            "high": PitchShifter(self.sr),
            "robot": Robot(self.sr),
            "echo": Echo(self.sr),
        }
        self._last_effect = "clean"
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
        effect = self.effect
        try:
            if effect != self._last_effect:  # efekt değişti: eski durum/kuyruğu temizle
                if effect in self.fx:
                    self.fx[effect].reset()
                self._last_effect = effect
            if effect in self.fx:
                x = self.fx[effect].process(x, self.levels[effect])
            x = np.clip(x, -1.0, 1.0).astype(np.float32, copy=False)
        except Exception:
            self.dsp_errors += 1  # efekt hata verirse temiz sesle devam et, akış kopmasın
        self.out_fifo.write(x)
        if self.monitor:
            self.mon_fifo.write(x)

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
        print(f"Giriş : {cfg['input_device']}")
        print(f"Çıkış : {cfg['output_device']}")
        print(f"Tahmini gecikme: ~{lat_ms:.0f} ms (pitch efektlerinde +~15 ms)")

    def set_monitor(self, on):
        """Monitor akışını açar/kapatır. Ana akışı etkilemez; hata olursa sadece monitor kapalı kalır."""
        if on and self.monitor_stream is None:
            name = self.cfg["monitor_device"]
            dev = find_device(name, "output") if name else sd.default.device[1]
            if dev is None or dev < 0:
                print("[Monitor] Cihaz bulunamadı.")
                return False
            try:
                self.mon_fifo.clear()
                self.monitor_stream = self._open_output(dev, self.mon_fifo)
                self.monitor_stream.start()
            except Exception as e:
                print(f"[Monitor] Açılamadı: {e}")
                self.monitor_stream = None
                return False
        self.monitor = on
        if not on and self.monitor_stream is not None:
            self._close(self.monitor_stream)
            self.monitor_stream = None
        return on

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

def make_icon(effect):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((2, 2, 62, 62), fill=EFFECTS[effect]["color"])
    letter = EFFECTS[effect]["name"][0]
    try:
        font = ImageFont.truetype("arialbd.ttf", 38)
    except OSError:
        font = ImageFont.load_default()
    draw.text((32, 33), letter, fill="white", font=font, anchor="mm")
    return img


class App:
    def __init__(self, cfg):
        self.cfg = cfg
        self.engine = Engine(cfg)
        self.quit_event = threading.Event()
        self.icon = None

    # --- bildirim ---
    def describe(self):
        e = self.engine.effect
        if e == "clean":
            return EFFECTS[e]["name"]
        level = self.engine.levels[e]
        value = f"{level:.2f}" if e == "echo" else f"{level:+.0f}" if e in ("deep", "high") else f"{level:.0f}"
        return f"{EFFECTS[e]['name']} ({value} {EFFECTS[e]['unit']})"

    def notify(self, freq):
        text = self.describe() + ("  [monitor açık]" if self.engine.monitor else "")
        print(f"[Efekt] {text}")
        if self.cfg["beep"]:
            # winsound.Beep bloklar; hotkey thread'ini tutmamak için ayrı thread
            threading.Thread(target=winsound.Beep, args=(freq, 70), daemon=True).start()
        if self.icon is not None:
            try:
                self.icon.icon = make_icon(self.engine.effect)
                self.icon.title = "ZorTune - " + text
                self.icon.update_menu()
            except Exception:
                pass

    # --- kısayol işlemleri (keyboard thread'inde çalışır, hızlı olmalı) ---
    def set_effect(self, effect):
        if self.engine.effect != effect:  # tuşu basılı tutunca tekrar tekrar sıfırlanmasın
            self.engine.effect = effect
            self.notify(BEEP_FREQ[effect])

    def change_level(self, direction):
        e = self.engine.effect
        if e == "clean":
            print("[Efekt] Temiz seste ayarlanacak ton yok.")
            return
        spec = EFFECTS[e]
        new = self.engine.levels[e] + direction * spec["step"]
        new = round(min(spec["max"], max(spec["min"], new)), 3)
        self.engine.levels[e] = new
        self.notify(1000 if direction > 0 else 400)

    def toggle_monitor(self):
        on = self.engine.set_monitor(not self.engine.monitor)
        print(f"[Monitor] {'Açık' if on else 'Kapalı'}")
        if self.cfg["beep"]:
            threading.Thread(target=winsound.Beep, args=(1200 if on else 300, 70), daemon=True).start()
        if self.icon is not None:
            self.icon.update_menu()

    def register_hotkeys(self):
        hk = self.cfg["hotkeys"]
        actions = {
            "clean": lambda: self.set_effect("clean"),
            "deep": lambda: self.set_effect("deep"),
            "high": lambda: self.set_effect("high"),
            "robot": lambda: self.set_effect("robot"),
            "echo": lambda: self.set_effect("echo"),
            "level_down": lambda: self.change_level(-1),
            "level_up": lambda: self.change_level(+1),
            "monitor": self.toggle_monitor,
        }
        for action, func in actions.items():
            key = hk.get(action)
            if not key:
                continue
            try:
                # suppress=False: tuş oyuna da iletilir
                keyboard.add_hotkey(key, func, suppress=False)
                print(f"  {key.upper():<10} {action}")
            except (ValueError, ImportError) as e:
                print(f"  [Uyarı] '{key}' kısayolu kaydedilemedi: {e}")

    # --- tepsi ---
    def run_tray(self):
        menu = pystray.Menu(
            pystray.MenuItem(lambda item: "Aktif: " + self.describe(), None, enabled=False),
            pystray.MenuItem("Monitor", lambda: self.toggle_monitor(),
                             checked=lambda item: self.engine.monitor),
            pystray.MenuItem("Çıkış", lambda: self.quit_event.set()),
        )
        self.icon = pystray.Icon("ZorTune", make_icon("clean"), "ZorTune - Temiz ses", menu)
        self.icon.run()

    def run(self):
        self.engine.start()
        print("\nKısayollar:")
        self.register_hotkeys()
        print("\nÇalışıyor. Çıkmak için tepsi simgesine sağ tık > Çıkış veya bu pencerede Ctrl+C.\n")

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
        print("Kapatılıyor...")
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
        self.engine.stop()  # ses cihazlarını serbest bırak
        if self.engine.dsp_errors:
            print(f"(Efekt işlenirken {self.engine.dsp_errors} blokta hata oldu, temiz sesle devam edildi.)")


def main():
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
