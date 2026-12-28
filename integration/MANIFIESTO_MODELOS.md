# Manifiesto de modelos descargados (SD-05)

**Autorización:** propietario, 19-12-2026 (comunicada por el organizador). **Ámbito:** paquetes de Stanza para es/fr/en con los procesadores de §3.1 y `intfloat/multilingual-e5-small` en revisión fija. Nada más.
**Ubicación:** `<dir_modelos>/stanza/` y `<dir_modelos>/embeddings/` (fuera del repositorio; sin copias de seguridad). Marcador de fin: `<dir_modelos>/.listo`.
**Entorno:** venv común de A (`torch==2.16.0+cpu`, `stanza==1.15.1`, `sentence-transformers==6.3.0`, `huggingface_hub==2.8.0`), Python 3.13.5, CPU, `HF_HUB_DISABLE_TELEMETRY=1`. Solo fuentes oficiales (Hugging Face `stanfordnlp/stanza-{es,fr,en}` vía la API de Stanza; `intfloat/multilingual-e5-small` vía `snapshot_download`). Una descarga cada vez, entre las 19:50 y las 20:15 CET. Ollama no se tocó.

## 1. Resumen

| Modelo | Versión / revisión | Licencia | Disco | Carga sin red | Pico RSS | Tiempos |
|---|---|---|---|---|---|---|
| Stanza es (tokenize, mwt, pos, lemma, depparse, ner, coref) | recursos 1.15.0 | Apache-2.0 (pesos); corpus: no verificado | 626,9 MiB | **FALLA** | — | — |
| Stanza fr (ídem) | recursos 1.15.0 | ídem | 508,5 MiB | **FALLA** | — | — |
| Stanza en (ídem) | recursos 1.15.0 | ídem | 517,3 MiB | **FALLA** | — | — |
| `intfloat/multilingual-e5-small` | `614241f622f53c4eeff9890bdc4f31cfecc418b3` | MIT | 470,4 MiB | **OK** (`HF_HUB_OFFLINE=1`, `local_files_only=True`, `trust_remote_code=False`) | 924,9 MiB (226,8 MiB tras importar torch) | carga en frío 27,75 s; codificación de un texto de 34 tokens 1,76 s (incluye calentamiento) |

E5: dimensión **384**, `max_seq_length` **512**, pooling de media + normalización (`modules.json`), tokenizador XLM-R. Texto sintético de medida: «El capitán Rodrigo regresó de Toledo. El criado Felipe aseguró que Rodrigo había robado una espada; Rodrigo negó esa acusación.» con prefijo `query: `. `torch.set_num_threads(4)`.

## 2. Incidencias

1. **Stanza no carga con el lock actual (bloqueante, A + organizador).** Con `download_method=None` y `HF_HUB_OFFLINE=1`, `stanza.Pipeline(lang, processors="tokenize,mwt,pos,lemma,depparse,ner")` falla en los tres idiomas en el primer procesador (`stanza/models/tokenization/trainer.py:116` → `torch.load`): `UnpicklingError: Cannot use weights_only=True with a checkpoint that is not in the zipfile format`. Todos los `.pt` salvo coref están en el formato antiguo de serialización (comprobado con `zipfile.is_zipfile`) y sus SHA-256 coinciden con los oficiales: no es una descarga corrupta, es incompatibilidad torch 2.16 ↔ recursos 1.15.0. No se usó `weights_only=False` ni se re-serializaron pesos. Memoria y tiempos de Stanza: **no medidos**.
2. **Coref necesita un modelo base no autorizado.** `udcoref_xlm-roberta-lora` declara `config.bert_model = FacebookAI/xlm-roberta-large` (leído del `.pt` con `weights_only=True`). Ese modelo (MIT, 2,1 GiB) no se descargó. Pendiente de decisión del propietario (`SOLICITUD_MODELOS.md` §5, D-1).
3. **Copia en la caché de Hugging Face.** Stanza 1.15 descarga a través de `hf_hub_download`, que deja una copia de los `.pt` en la caché de usuario de Hugging Face (1,4 GiB) además de `<dir_modelos>/stanza/`. No se ha borrado (requiere autorización); puede eliminarse sin afectar a `<dir_modelos>`.
4. El fichero de coref es idéntico en los tres idiomas y se guarda tres veces (3 × 129,6 MiB).

## 3. Ficheros de `intfloat/multilingual-e5-small`

| Fichero | Bytes | SHA-256 |
|---|---:|---|
| `model.safetensors` | 470 641 600 | `1a55775f53449dac10a2bcbc312469fac40b96d53198c407081a831f81c98477` |
| `tokenizer.json` | 17 082 730 | `0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39` |
| `sentencepiece.bpe.model` | 5 069 051 | `cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865` |
| `config.json` | 655 | `69137736cab8b8903a07fe8afaafdda25aac55415a12a55d1bffa9f581abf959` |
| `modules.json` | 387 | `c6e29747481e8b5dd2b58401966aeac910de39092f90cda9a704b1545f902b04` |
| `sentence_bert_config.json` | 57 | `948201d8329907aae938fa62f9ceeed53f5694dacc2b87b9f3b78b37ee986529` |
| `1_Pooling/config.json` | 200 | `987f7a67a38fa564c849bb5d277c52ab9088a84368fc0be31a354125aebb12a0` |
| `tokenizer_config.json` | 443 | `a1d6bc8734a6f635dc158508bef000f8e2e5a759c7d92f984b2c86e5ff53425b` |
| `special_tokens_map.json` | 167 | `d05497f1da52c5e09554c0cd874037a083e1dc1b9cfd48034d1c717f1afc07a7` |
| `README.md` (ficha) | 497 538 | `0038de97aee16258cecbad7ffda4b4febd6953e747a00e0ddbc8e6ed241e9c1c` |

## 4. Ficheros de Stanza (recursos 1.15.0)

| Fichero (relativo a `<dir_modelos>/stanza/`) | MiB | SHA-256 |
|---|---:|---|
| `en/backward_charlm/1billion.pt` | 21.7 | `5d8cb2306650e4fc2b4f7517cc0fb33b38269e05bbf8d05e712e481471052225` |
| `en/coref/udcoref_xlm-roberta-lora.pt` | 129.6 | `fc309bd15841dc40a7001e68863cfd3e667d5ac25bab8019a457c63ffd5c47ed` |
| `en/depparse/combined_charlm.pt` | 135.8 | `e2b22ebadcfd35998f64f2beec01faa6a3854d582ba55d60dc412a1db0010752` |
| `en/forward_charlm/1billion.pt` | 21.7 | `8a32ac2226dda8ea5d30f2a15fe3f835639977f299cfda315ce1b8a656596fd2` |
| `en/lemma/combined_nocharlm.pt` | 6.1 | `02cd531592ff0ebca2d3334d935ae792d4d4ea7d1ba2699b6d2a1ab76ae10279` |
| `en/mwt/combined.pt` | 0.5 | `daa12616ba687534ce00cca11835b0fb9c3e15a2d2d48586a50d8de14e02a997` |
| `en/ner/ontonotes-ww-multi_charlm.pt` | 62.7 | `d9099d2a9f0133fa8f41a0662b22cf0f0524a43c9972c10ffdadfed06b2c1848` |
| `en/pos/combined_charlm.pt` | 37.0 | `5e05528957de2470e36bcaa8250312970fb9ce069f368a13aca0a2dc5b829c66` |
| `en/pretrain/conll17.pt` | 101.8 | `edde4c195f91ba45aab3f3a6254202011f284559da8a5ead5e62ce522f819c5e` |
| `en/tokenize/combined_nocharlm.pt` | 0.6 | `becae178f59cd8adba655a9dc8b3cac68311e1706da0a331706c7804f0d0c42d` |
| `es/backward_charlm/newswiki.pt` | 19.1 | `bc1892d2d044c13668f449621cd85fac14e698aed107f9eea8fcae8f16fb595e` |
| `es/coref/udcoref_xlm-roberta-lora.pt` | 129.6 | `fc309bd15841dc40a7001e68863cfd3e667d5ac25bab8019a457c63ffd5c47ed` |
| `es/depparse/combined_charlm.pt` | 133.0 | `9d83af22938e103c1cfbf678c117d8f9c2c06a03c8c5a17a26cdd9ce2ba1e3a4` |
| `es/forward_charlm/newswiki.pt` | 19.1 | `a8edffc309f86e8e31212eb15f90f188af2f93132d55a4dff17680d06308d2ea` |
| `es/lemma/combined_nocharlm.pt` | 5.8 | `acc745b47c4878d423a00bcb3b5d819cf3cbd043e7105981c690cf8079526b2e` |
| `es/mwt/combined.pt` | 0.6 | `940f87ac09794f4dc3c9f0ede9916642df8f43067bf8202b766936ac360fe3eb` |
| `es/ner/conll02.pt` | 63.9 | `894dc65c55b945a2b7f2afd126803a3a5317732a40797d73559c281f29f0b18b` |
| `es/pos/combined_charlm.pt` | 36.4 | `b4b967c692a02d9fabe9fe1d217289814a18648c6b848da5a58229feafb81b24` |
| `es/pretrain/conll17.pt` | 101.9 | `d0c4fbb5a061f5fcca8855efbae04358313a1f00526e1a744986f5180c80846b` |
| `es/pretrain/fasttextwiki.pt` | 117.0 | `f126cb3fb962883ba73d97f535e30eb1034afcad64d881ea2a5eb462ae2c7eb8` |
| `es/tokenize/combined_nocharlm.pt` | 0.6 | `ed4a59d0dc061e1e358480c78ef70a43c37322a7e36ac5b99c834800d48fd112` |
| `fr/backward_charlm/newswiki.pt` | 19.2 | `3ae24cade5cdca7d68193196a942a177af81fbc5d3b5ebb4550ff7b89023b09c` |
| `fr/coref/udcoref_xlm-roberta-lora.pt` | 129.6 | `fc309bd15841dc40a7001e68863cfd3e667d5ac25bab8019a457c63ffd5c47ed` |
| `fr/depparse/combined_charlm.pt` | 141.9 | `5ad85cd10e385894152154863c14f621b7d747c67c84eb8597039da12832315a` |
| `fr/forward_charlm/newswiki.pt` | 19.2 | `a6874f7670f84c8bd9e57d5dcbafdfe7d7cbae2457c79975040709f1d69ca119` |
| `fr/lemma/combined_nocharlm.pt` | 2.7 | `31dd152c13d1d713085127e7b30d91e70e88652da4c2ea33c4b6f7d34d810177` |
| `fr/mwt/combined.pt` | 0.5 | `a46bc4149531762c2fd79d70eeaaff80479aa6852a08516ab0db567859c8cec0` |
| `fr/ner/wikinergold_charlm.pt` | 60.0 | `46b5a5dfa920ab057a560067e1a64770a259ff42774c0bc10d278616d7b8cf3e` |
| `fr/pos/combined_charlm.pt` | 33.0 | `e40eb06786fa691e84aa6ee1ff2321b37f9ff9cb9bf3fe4de94b63793b626f89` |
| `fr/pretrain/conll17.pt` | 102.0 | `c8c456c1a48fba32d4ab827ae7d3fec40457f58ead7e1977b6267afc37474a3c` |
| `fr/tokenize/combined_nocharlm.pt` | 0.6 | `622a7613d78623cda63e53fc72f84c49b2f64ad959c0f6aeb51355b963eda78f` |
| `resources.json` | 0.5 | `f8eebdb790561144f7bf34b1d61eb1ff33019b7e3dcdd2cf236c6c0a40c574c7` |

Los SHA-256 coinciden con el `oid` LFS publicado por Hugging Face para la etiqueta `v1.15.0` de cada repositorio.

## 5. Cómo se comprobó

- Descarga: `stanza.download(lang, model_dir=<dir_modelos>/stanza, package=None, processors={…}, resources_version="1.15.0")` por idioma; `huggingface_hub.snapshot_download("intfloat/multilingual-e5-small", revision="614241f6…", local_dir=…, allow_patterns=[config, tokenizador, pooling, model.safetensors, README])`.
- Carga sin red: proceso nuevo por modelo con `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1`; Stanza con `download_method=None`; E5 con `local_files_only=True`. Pico RSS por `getrusage(RUSAGE_SELF).ru_maxrss`.
- Prueba opcional del repositorio: `S9K_E5_DIR=<dir_modelos>/embeddings/multilingual-e5-small python -m pytest integration -k e5_real` → 1 passed (dimensión 384, límite 512, el perfil «sirviente de un comerciante» recupera primero al Felipe criado frente al Felipe rey). Es una comprobación de carga, no una métrica.
