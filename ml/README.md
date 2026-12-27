# Stem-to-MIDI-Pipeline (`ml/`) – YourMT3+-First

Isolierte Python-Umgebung unter `ml/.venv`, kompatibel mit **GTX 1060 (`sm_61`, 3–6 GB VRAM)** und **RTX 4070 Super (`sm_89`, 12 GB VRAM)**.

> **Wichtiger CUDA-Hinweis (GTX 1060):**
> PyTorch `cu128` (ab 2.8) unterstützt Pascal (`sm_61`) nicht mehr. Deshalb pinnt `ml/setup_models.py` automatisch **`torch==2.6.0` + `torchaudio==2.6.0` (`cu124`)**, das sowohl auf einer **GTX 1060** als auch auf einer **RTX 4070 Super** läuft.

## Hardware-Profile (automatisch gewählt)

| GPU / VRAM | Precision | `batch_size` | Empfohlenes Modell | Max. Chunk |
| :--- | :--- | :--- | :--- | :--- |
| CPU (Fallback) | `fp32` | `1` | `ymt3_plus` | `30 s` |
| GTX 1060 3 GB (`sm_61`) | `fp32` | `1` | `ymt3_plus` | `30 s` |
| GTX 1060 6 GB (`sm_61`) | `fp32` | `2` | `ymt3_plus` | `60 s` |
| RTX 4070 Super 12 GB (`sm_89`) | `bf16` | `8` | `yptf_moe` | `120 s` |

## Hardware & Status prüfen (ohne Download)

```powershell
ml\.venv\Scripts\python.exe ml\setup_models.py --check-only
```

## PyTorch (`cu124`) + YourMT3+ installieren (ca. 2.5–4 GB Download)

```powershell
ml\.venv\Scripts\python.exe ml\setup_models.py --install-torch --model ymt3_plus
```

Für größere GPUs (z. B. 12 GB VRAM) optional `--model yptf_moe` übergeben.

## Direktes Transkribieren (CLI)

```powershell
ml\.venv\Scripts\python.exe ml\transcribe_stem.py --audio stem.wav --instrument-type drums --drum-map ad2 --groove-strength 0.5 --max-shift-ms 25
```

Alle Logs/Fortschritte gehen nach `stderr` (`PROGRESS <0..1> <msg>`), nur das finale JSON geht nach `stdout`.
