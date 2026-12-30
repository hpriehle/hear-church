"""How long each default voice takes to make a line, against how long the line lasts (docs/voice-speed.md).

  HEARCHURCH_HOME=<folder with models/piper> uv run --extra linux --extra wolof python tests/bench_voice_speed.py
      [--langs uk fr] [--busy 2] [--rounds 3] [--wav DIR]

A line is made by the app's own engine (make_tts with the language's default voice), as in a meeting. Prints per
voice and line: its length, seconds to make it / length (median and worst), CPU seconds / length, and the load
average. --busy N keeps N other cores busy meanwhile. --wav keeps the sound of each line. Nothing is played.
Not a test: pytest does not collect it.
"""
from __future__ import annotations

import argparse
import os
import statistics
import subprocess
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# A short, a normal and a long line of a talk (about 2, 6 and 12 s).
LINES = {
    "fr": ["Le Seigneur nous aime.", "Quand nous prions avec foi, le Seigneur nous entend, même si la réponse ne vient pas tout de suite.",
           "Souvenons-nous de ceux qui ont besoin de notre aide, et servons-les avec amour. Le Sauveur nous a appris à nous pardonner les uns aux autres, comme il nous pardonne, et à ne jamais laisser personne seul dans la peine."],
    "wo": ["Yàlla dafa nu bëgg.", "Su nuy ñaan ak ngëm, Boroom bi dina nu déglu, donte tontu li ñëwul ci saa si.",
           "Nanu fàttaliku ñi soxla sunu ndimbal, te jàppale leen ak mbëggeel. Musalkat bi jàngal na nu ñu baale sunu moroom, ni mu nu baale, te bañ a bàyyi kenn moom kese ci naqar."],
    "es": ["El Señor nos ama.", "Cuando oramos con fe, el Señor nos escucha, aunque la respuesta no llegue de inmediato.",
           "Recordemos a los que necesitan nuestra ayuda y sirvámosles con amor. El Salvador nos enseñó a perdonarnos unos a otros, como Él nos perdona, y a no dejar nunca a nadie solo en su dolor."],
    "ru": ["Господь любит нас.", "Когда мы молимся с верой, Господь слышит нас, даже если ответ приходит не сразу.",
           "Давайте помнить о тех, кто нуждается в нашей помощи, и служить им с любовью. Спаситель учил нас прощать друг друга, как Он прощает нас, и никогда не оставлять никого одного в беде."],
    "pt": ["O Senhor nos ama.", "Quando oramos com fé, o Senhor nos ouve, mesmo que a resposta não venha imediatamente.",
           "Lembremo-nos dos que precisam da nossa ajuda e sirvamos a eles com amor. O Salvador nos ensinou a perdoar uns aos outros, como Ele nos perdoa, e a nunca deixar ninguém sozinho na sua dor."],
    "uk": ["Господь любить нас.", "Коли ми молимося з вірою, Господь чує нас, навіть якщо відповідь приходить не відразу.",
           "Пам'ятаймо про тих, хто потребує нашої допомоги, і служімо їм з любов'ю. Спаситель навчав нас прощати одне одного, як Він прощає нас, і ніколи не залишати нікого на самоті в біді."],
    "fa": ["خداوند ما را دوست دارد.", "وقتی با ایمان دعا می‌کنیم، خداوند صدای ما را می‌شنود، حتی اگر پاسخ فوراً نیاید.",
           "بیایید کسانی را که به کمک ما نیاز دارند به یاد داشته باشیم و با محبت به آنها خدمت کنیم. نجات‌دهنده به ما آموخت که یکدیگر را ببخشیم، همان‌طور که او ما را می‌بخشد، و هرگز کسی را در رنج تنها نگذاریم."],
    "ne": ["प्रभुले हामीलाई प्रेम गर्नुहुन्छ।", "जब हामी विश्वाससाथ प्रार्थना गर्छौं, प्रभुले हाम्रो कुरा सुन्नुहुन्छ, उत्तर तुरुन्तै नआए पनि।",
           "हाम्रो सहायता चाहिने मानिसहरूलाई सम्झौं र उनीहरूलाई प्रेमले सेवा गरौं। मुक्तिदाताले हामीलाई एक अर्कालाई क्षमा गर्न सिकाउनुभयो, जसरी उहाँले हामीलाई क्षमा गर्नुहुन्छ, र कसैलाई पनि दुःखमा एक्लै नछोड्न।"],
    "vi": ["Chúa yêu thương chúng ta.", "Khi chúng ta cầu nguyện với đức tin, Chúa nghe chúng ta, ngay cả khi câu trả lời không đến ngay.",
           "Chúng ta hãy nhớ đến những người cần sự giúp đỡ và phục vụ họ với tình yêu thương. Đấng Cứu Rỗi đã dạy chúng ta tha thứ cho nhau, như Ngài tha thứ cho chúng ta, và đừng bao giờ để ai một mình trong đau khổ."],
    "zh": ["主爱我们。", "当我们凭信心祷告时，主会垂听，即使答案没有马上来到。",
           "让我们记住那些需要我们帮助的人，用爱心为他们服务。救主教导我们要彼此宽恕，正如祂宽恕我们一样，永远不要让任何人独自承受痛苦。我们一起努力，就能成为祂手中的工具。"],
    "en": ["The Lord loves us.", "When we pray with faith, the Lord hears us, even when the answer does not come at once.",
           "Let us remember those who need our help, and serve them with love. The Savior taught us to forgive one another, as He forgives us, and never to leave anyone alone in their sorrow."],
    "lv": ["Tas Kungs mūs mīl.", "Kad mēs lūdzam ar ticību, Tas Kungs mūs dzird, pat ja atbilde nenāk uzreiz.",
           "Atcerēsimies tos, kam vajadzīga mūsu palīdzība, un kalposim viņiem ar mīlestību. Glābējs mums mācīja piedot cits citam, kā Viņš piedod mums, un nekad neatstāt nevienu vienu bēdās."],
}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--langs", nargs="+", default=list(LINES))
    ap.add_argument("--busy", type=int, default=0, help="other cores kept busy")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--wav", type=Path)
    a = ap.parse_args()

    from app.config import Settings, tts_for
    from app.tts.engines import make_tts
    from app.tts.normalize import speechify

    sr = Settings().stream.sample_rate
    busy = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(a.busy)]
    try:
        print(f"{a.busy} other cores kept busy, {a.rounds} rounds, {os.cpu_count()} cores")
        print("voice                    line     length  make/length median  worst  cpu/length  load")
        for code in a.langs:
            try:
                tts = make_tts(tts_for(Settings(), code), sr)
                tts.synth(speechify(code, LINES[code][0]))   # the first line also warms the model up
            except Exception as e:
                print(f"{code}: not measured ({e})", flush=True)
                continue
            for name, text in zip(("short", "normal", "long"), LINES[code]):
                wall, cpu = [], []
                for _ in range(a.rounds):
                    t0, c0 = time.monotonic(), time.process_time()
                    pcm = tts.synth(speechify(code, text))
                    s = len(pcm) / sr
                    wall.append((time.monotonic() - t0) / s)
                    cpu.append((time.process_time() - c0) / s)
                load = os.getloadavg()[0] if hasattr(os, "getloadavg") else float("nan")
                print(f"{tts.voice:<24} {name:<7} {s:5.1f} s  {statistics.median(wall):18.2f}  {max(wall):5.2f}  "
                      f"{statistics.median(cpu):10.2f}  {load:4.1f}", flush=True)
                if a.wav:
                    a.wav.mkdir(parents=True, exist_ok=True)
                    with wave.open(str(a.wav / f"{tts.voice}-{name}.wav"), "wb") as w:
                        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
                        w.writeframes(pcm.tobytes())
    finally:
        for p in busy:
            p.kill()


if __name__ == "__main__":
    main()
