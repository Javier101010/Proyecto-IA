"""Genera la voz pregrabada del juego, una sola vez.

Por defecto usa voces neuronales de Microsoft (edge-tts, necesita internet solo al generar),
que suenan mucho más naturales que Piper. Si --voz no termina en "Neural" se usa Piper (offline).

Como todos los textos son fijos, se sintetizan de antemano: la voz es la misma en cualquier
dispositivo y no depende de internet. Reúne los textos del generador de respuestas (todas las
combinaciones del banco de escenarios) y los textos fijos del frontend, y escribe:
  frontend/static/audio/<hash>.mp3   un audio por texto
  frontend/src/lib/audio.json        índice texto → archivo (lo usa frontend/src/lib/voz.ts)
Los textos que no estén en el índice (p. ej. los de error, "... no va aquí") se leen con la voz del navegador.

Uso (desde backend/):
    uv run --with edge-tts python -m ia_models.herramientas.generar_audios --forzar
    uv run --with edge-tts python -m ia_models.herramientas.generar_audios --voz es-MX-DaliaNeural --forzar
Voces disponibles: uvx edge-tts --list-voices | grep ^es-

Con una voz de Fish Audio (--voz es el ID del modelo, 32 caracteres hex; clave en FISH_API_KEY):
    FISH_API_KEY=... uv run python -m ia_models.herramientas.generar_audios --voz e66644c5b4c842778fd3dc894f2eb3d4 --forzar

Con Piper (requiere ffmpeg y la voz en backend/.voces):
    cd .voces && uvx --from piper-tts python -m piper.download_voices es_MX-claude-high
    uv run --with piper-tts python -m ia_models.herramientas.generar_audios --voz es_MX-claude-high --forzar
"""

import argparse
import hashlib
import json
import os
import re
import urllib.request
import subprocess
import wave
from pathlib import Path

from ia_models import generador
from ia_models.entorno import CATEGORIAS, Ayuda, Partida, Ronda
from ia_models.escenarios import Banco, cargar_banco

BACKEND = Path(__file__).resolve().parents[2]
FRONTEND = BACKEND.parent / "frontend"
SALIDA = FRONTEND / "static" / "audio"
INDICE = FRONTEND / "src" / "lib" / "audio.json"
# Textos fijos del frontend: frases de Uku (m('...')) y llamadas hablar('...').
PATRON_FRONTEND = re.compile(r"""(?:\bm\(\s*|\bhablar\(\s*)'([^']+)'""")


def textos_backend(banco: Banco) -> set[str]:
    textos: set[str] = set()
    for e in banco.escenarios.values():
        # Debe coincidir con frontend/src/routes/+page.svelte (al tocar un paisaje).
        textos.add(f"Vamos a {e.nombre}.")
        for c in CATEGORIAS:
            textos.add(generador.pregunta(banco, e, c).texto)
        # Resumen: una partida completa. Las frases de "no va en..." no se graban (voz del navegador).
        partida = Partida(banco, e)
        for c in CATEGORIAS:
            partida.rondas.append(Ronda(c, e.objetivo[c], [], elegidos=[e.objetivo[c]], resuelta=True))
        textos.add(generador.resumen(banco, partida)[0].texto)

    una = next(iter(banco.escenarios.values()))
    for c in CATEGORIAS:
        for elemento in banco.elementos_de(c):
            textos.add(generador.acierto(banco, elemento).texto)  # los errores no se graban
            partida = Partida(banco, una, rondas=[Ronda(c, elemento, [])])
            textos |= {generador.ayuda(banco, partida, a).texto for a in Ayuda}
    return textos


def textos_frontend() -> set[str]:
    textos: set[str] = set()
    for archivo in (FRONTEND / "src").rglob("*"):
        if archivo.suffix in (".ts", ".svelte"):
            textos |= set(PATRON_FRONTEND.findall(archivo.read_text(encoding="utf-8")))
    return textos


def nombre(texto: str) -> str:
    return hashlib.sha1(texto.encode()).hexdigest()[:12] + ".mp3"


def fish_audio(texto: str, voz: str, velocidad: float, clave: str) -> bytes:
    pedido = urllib.request.Request(
        "https://api.fish.audio/v1/tts",
        data=json.dumps({"text": texto, "reference_id": voz, "format": "mp3", "prosody": {"speed": velocidad}}).encode(),
        headers={"Authorization": f"Bearer {clave}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(pedido, timeout=60) as r:
        return r.read()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--voz", default="es-PE-CamilaNeural", help="voz de edge-tts (…Neural), ID de Fish Audio o modelo de Piper")
    parser.add_argument("--lento", type=float, default=1.15, help="mayor que 1 habla más pausado")
    parser.add_argument("--tono", default="+10Hz", help="tono de edge-tts; más alto suena más infantil")
    parser.add_argument("--forzar", action="store_true", help="regenera también los audios existentes")
    args = parser.parse_args()

    fish = re.fullmatch(r"[0-9a-f]{32}", args.voz) is not None
    neural = args.voz.endswith("Neural")
    if fish:
        clave = os.environ.get("FISH_API_KEY") or parser.error("falta la variable FISH_API_KEY")
    elif neural:
        import edge_tts  # solo se necesita para generar

        velocidad = f"{round(100 / args.lento - 100):+d}%"
    else:
        from piper import PiperVoice, SynthesisConfig

        voz = PiperVoice.load(BACKEND / ".voces" / f"{args.voz}.onnx")
        config = SynthesisConfig(length_scale=args.lento)
    SALIDA.mkdir(parents=True, exist_ok=True)

    textos = sorted(textos_backend(cargar_banco()) | textos_frontend())
    print(f"{len(textos)} textos, {sum(map(len, textos))} caracteres")
    indice = {}
    for i, texto in enumerate(textos, 1):
        mp3 = SALIDA / nombre(texto)
        indice[texto] = mp3.name
        if mp3.exists() and not args.forzar:
            continue
        if fish:
            mp3.write_bytes(fish_audio(texto, args.voz, 1 / args.lento, clave))
            print(f"[{i}/{len(textos)}] {texto}")
            continue
        if neural:
            edge_tts.Communicate(texto, args.voz, rate=velocidad, pitch=args.tono).save_sync(str(mp3))
            print(f"[{i}/{len(textos)}] {texto}")
            continue
        wav = mp3.with_suffix(".wav")
        with wave.open(str(wav), "wb") as w:
            voz.synthesize_wav(texto, w, syn_config=config)
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-ac", "1", "-b:a", "48k", str(mp3)],
            check=True,
        )
        wav.unlink()
        print(f"[{i}/{len(textos)}] {texto}")

    # Se borran los audios de textos que ya no existen.
    for viejo in SALIDA.glob("*.mp3"):
        if viejo.name not in indice.values():
            viejo.unlink()
    INDICE.write_text(json.dumps(indice, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(indice)} textos → {SALIDA}")


if __name__ == "__main__":
    main()
