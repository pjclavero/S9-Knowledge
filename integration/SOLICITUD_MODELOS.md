# Solicitud única de modelos (B02.4, tarea B0 — SD-05)

**Equipo:** B (integración). **Fecha:** 19-12-2026. **Especificación:** `docs/IMPLEMENTACION_MOTOR_INTEGRADO.md` §1.1, §3.1, §5.3 y §14.

**Estado:** el propietario autorizó el 19-12-2026 la descarga de los paquetes de Stanza (castellano, francés e inglés, procesadores de §3.1) y de `intfloat/multilingual-e5-small` en revisión fija. La descarga está hecha y registrada en [`MANIFIESTO_MODELOS.md`](MANIFIESTO_MODELOS.md). Esta solicitud conserva los metadatos en los que se basó y deja **decisiones pendientes** (§5).

Metadatos obtenidos solo de fuentes públicas de lectura: `resources_1.15.0.json` de `stanfordnlp/stanza-resources`, API de metadatos de Hugging Face (`/api/models/...` y `/tree/...`) y PyPI. Antes de la autorización no se descargó ningún peso.

## 1. Versiones de referencia (lock de A)

| Componente | Versión | Fuente |
|---|---|---|
| stanza | 1.15.1 | `engine/requirements.txt` de A |
| Recursos de Stanza | **1.15.0** (`DEFAULT_RESOURCES_VERSION` de stanza 1.15.1; no existe `resources_1.15.1.json`) | `stanza.resources.common` |
| sentence-transformers | 6.3.0 | lock de A |
| torch | 2.16.0+cpu | lock de A |
| transformers / peft | 5.27.1 / 0.22.0 | lock de A |

## 2. Stanza: paquetes imprescindibles por idioma

Selección **por procesador** (no el paquete `default`, que añade `sentiment` y `constituency`, que no se usan). Las dependencias (`pretrain`, `forward_charlm`, `backward_charlm`) las arrastra el procesador que las exige.

| Procesador | es | fr | en |
|---|---|---|---|
| tokenize | `combined_nocharlm` | `combined_nocharlm` | `combined_nocharlm` |
| mwt | `combined` (existe) | `combined` (existe) | `combined` (existe) |
| pos | `combined_charlm` | `combined_charlm` | `combined_charlm` |
| lemma | `combined_nocharlm` | `combined_nocharlm` | `combined_nocharlm` |
| depparse | `combined_charlm` | `combined_charlm` | `combined_charlm` |
| ner | `conll02` (PER, LOC, ORG, MISC) | `wikinergold_charlm` | `ontonotes-ww-multi_charlm` |
| coref | `udcoref_xlm-roberta-lora` (opcional en Stanza) | `udcoref_xlm-roberta-lora` | `udcoref_xlm-roberta-lora` |
| dependencias | `pretrain/conll17`, `pretrain/fasttextwiki` (por ner), `charlm/newswiki` | `pretrain/conll17`, `charlm/newswiki` | `pretrain/conll17`, `charlm/1billion` |
| **Tamaño en disco** | **626,9 MiB** | **508,5 MiB** | **517,3 MiB** |

Total de los tres idiomas: 1 652,8 MiB (`.pt`) + `resources.json` (0,5 MiB). El fichero de coref es el mismo en los tres idiomas (SHA-256 `fc309bd1…`, 129,6 MiB) y Stanza lo guarda una vez por idioma.

**Coref — dependencia no incluida en el paquete.** `udcoref_xlm-roberta-lora` es un adaptador LoRA. Su configuración interna (leída del propio `.pt`, `config.bert_model`) exige el modelo base **`FacebookAI/xlm-roberta-large`**, que Stanza carga desde Hugging Face al construir el pipeline: revisión `c23d21b0620b635a76227c604d44e43a9f0ee389`, licencia MIT, 561 M parámetros, `model.safetensors` de 2 140,8 MiB. **No está autorizado ni descargado** (la autorización cubre solo los paquetes de Stanza; §5, D-1). Sin él, el procesador `coref` no puede cargarse sin red.

**Licencias.** Código de Stanza: Apache-2.0. Repositorios de modelos `stanfordnlp/stanza-es|fr|en` en Hugging Face: etiqueta `license:apache-2.0`. La licencia de los **corpus de entrenamiento** no consta en los metadatos públicos leídos (AnCora, GSD, CoNLL-02, WikiNER-gold, OntoNotes, CoNLL17, fastText Wiki, UD Coref tienen licencias propias, algunas no comerciales, p. ej. OntoNotes vía LDC). Se declara como **no verificado**: la etiqueta Apache-2.0 del repositorio de pesos no acredita por sí sola la licencia de los datos.

## 3. Un modelo de embeddings

| Dato | `intfloat/multilingual-e5-small` (propuesta) | `qwen3-embedding:0.6b` (DP-11, autorización condicional previa) |
|---|---|---|
| Revisión | `614241f622f53c4eeff9890bdc4f31cfecc418b3` | HF `Qwen/Qwen3-Embedding-0.6B` `97b0c614…`; en Ollama, la etiqueta de la biblioteca de Ollama (digest a fijar) |
| Licencia | MIT | Apache-2.0 |
| Parámetros | 117,7 M (F32) | 595,8 M (BF16) |
| Dimensión | 384 | 1 024 (admite reducción MRL) |
| Entrada máxima | 512 tokens | 32 768 tokens |
| Pesos | `model.safetensors` 448,8 MiB (descarga total 470 MiB con tokenizador) | 1 136 MiB en HF (BF16); el GGUF de Ollama depende de la cuantización |
| Prefijos | `query: ` / `passage: `; para similitud simétrica, `query: ` en ambos lados | Instrucción de tarea en la consulta |
| Dónde corre | En proceso (CPU), Sentence Transformers, sin servicio nuevo | En el servidor de IA (Ollama), en la misma cola única que Qwen 2.5 7B |
| RSS medido | **925 MiB de pico** (incluye ~227 MiB de torch), carga 27,8 s en frío | No medido |

**Comparación honesta.** E5-small: modelo pequeño, contexto de 512 tokens (suficiente para perfiles rotulados; los perfiles más largos se rechazan, no se truncan), corre fuera de Ollama y no compite con la cola de generación ni provoca recargas de Qwen. Qwen3-Embedding-0.6B: mejor calidad declarada en sus fichas y contexto mucho mayor, pero compartiría la cola de concurrencia 1 de Ollama (cada cambio de modelo puede forzar descargar/recargar Qwen 2.5 7B si no caben ambos) y hoy el servidor de IA está bloqueado para inferencia. Ninguna de las dos calidades está medida en nuestro material; la arquitectura usa Sentence Transformers para comparar en ambos casos. **Recomendación de B: e5-small** (ya descargado y verificado sin red). El propietario elige **uno solo**; no se instalan los dos.

## 4. Memoria, disco y convivencia con `qwen2.5:7b`

Anfitrión de la medición: 8,9 GiB de RAM, 7,6 GiB de swap, 8 vCPU, disco al 86 % (20 GiB libres tras las descargas).

| Componente | Disco | Memoria |
|---|---|---|
| Stanza es+fr+en (sin base de coref) | 1,7 GiB | **No medida**: no carga con el lock actual (§5) |
| xlm-roberta-large (base de coref) | 2,1 GiB | Estimación: ≥ 2,3 GiB solo de pesos F32 + activaciones crecientes con la ventana (§3.3 de la especificación) |
| e5-small | 0,47 GiB | 925 MiB de pico medido |
| `qwen2.5:7b` (Ollama) | 4,7 GB | Estimación: 5–5,5 GiB con `num_ctx` 8192 |

Si el motor corre en el mismo anfitrión que Ollama, Qwen + coref + Stanza + e5 **no caben** a la vez en ~9 GiB sin swap. Propuesta: **carga por fases** dentro de un trabajo: (1) Stanza de un idioma (+ coref) sobre todas las ventanas del lote, liberar; (2) e5 para perfiles y lookup, liberar o mantener (925 MiB); (3) LangExtract + Qwen. Un idioma cada vez, `torch.set_num_threads` acotado. La cifra de Stanza se medirá en cuanto cargue.

## 5. Decisiones pendientes

- **D-1 (propietario):** autorizar o no `FacebookAI/xlm-roberta-large` @ `c23d21b0…` (MIT, 2,1 GiB). Sin él no hay correferencia de Stanza; el motor tendría que declarar la degradación (§3.3).
- **D-2 (A + organizador, bloqueante):** con `torch==2.16.0+cpu` **ningún** paquete de Stanza 1.15.0 carga. Los `.pt` de tokenize, mwt, pos, lemma, depparse, ner, pretrain y charlm están en el formato de serialización antiguo (no zip; SHA-256 idénticos a los oficiales) y torch 2.16 rechaza `weights_only=True` con ese formato (`UnpicklingError` en `stanza/models/tokenization/trainer.py:116`). No se aplica `weights_only=False` (ejecución arbitraria de código) ni se re-serializan pesos. Hace falta fijar en el lock una versión de torch compatible con esos recursos y comprobarla.
- **D-3 (propietario):** elegir un único modelo de embeddings (§3).
