# Selección de la arquitectura del motor (B02.1 a B02.3)

**Responsable:** Equipo A (`ENCARGO_EQUIPO_A_B02.md`). **Revisa:** organizador (revisión independiente única). **Aprueba:** propietario (B02.3).

**Estado:** pendiente; lo completa A en `equipo-a/motor`.

Único documento de la selección (DO-10). Distingue siempre lo **medido** de lo **estimado** y cita la evidencia de código: repositorio, versión o commit, y ruta del archivo.

## 1. Tecnologías revisadas y descartes (B02.1)

Para cada tecnología: versión o commit revisado, licencia, dependencias, telemetría y salidas de red, modelo de datos, interfaces públicas y motivo de descarte, si lo hay.

## 2. Matriz de capacidades

Una única matriz: capacidades (extracción, calidad y evidencias, idioma, arquitectura, rendimiento y coste) frente a tecnologías y combinaciones finalistas. Cada celda lleva una de estas clases:
- nativa;
- por configuración;
- adaptación pequeña;
- desarrollo propio significativo;
- no disponible;
- incompatible;
- no verificada.

Cada clase lleva su evidencia.

## 3. Arquitecturas combinadas consideradas

Combinaciones analizadas, las 12 condiciones de la orden del propietario (§7) y el resultado de cada una.

## 4. Comprobaciones prácticas (B02.2)

- Reparto previo del presupuesto de 60 min.
- Finalistas, fragmentos y configuración.
- Llamadas, tokens, tiempos, errores, carga en frío, tiempo total y recursos.
- Consumo acumulado.

## 5. Arquitectura recomendada (B02.3)

- Bibliotecas, con versión, y responsabilidad exacta de cada una.
- Si son dos: extracción, identidad, consolidación, evidencias, atributos, eventos y fechas, datos e interfaces intercambiados, almacenamiento, funciones desactivadas, código propio y ventaja frente a una sola.
- Flujo de datos desde `SourceChunk` hasta `KnowledgeBatch`.
- Componentes reutilizados (también de `legacy/v3/`) y componentes por desarrollar.
- Dependencias, recursos y modelos.
- Esfuerzo estimado, rendimiento esperado y riesgos pendientes.

## 6. Plan de implementación de B02.4

## 7. Confirmación

No se ha empezado ninguna adaptación ni implementación definitiva.
