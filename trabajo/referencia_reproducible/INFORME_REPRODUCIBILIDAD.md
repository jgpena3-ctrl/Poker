# Nueva referencia reproducible - PostflopRangeModel

**Etiqueta:** `NUEVA_REFERENCIA_REPRODUCIBLE`

**Fecha UTC:** 2026-11-27T03:37:21.198962+00:00

**Ventana de datos:** `H_0001`-`H_0926` (877 manos fiables).
No se cargaron `H_1375`-`H_1458` ni ninguna mano posterior en el
entrenamiento ni en el split.

## Split determinista

- Metodo: `sorted(set(hand_ids))` -> `random.Random(42).shuffle()`
  -> primer `int(0.8*n)` como train.
- Total: 877 manos; train: 701; test: 176.
- Listas exactas: `train_ids.json`, `test_ids.json` (y `.txt`).
- SHA256 train IDs: `5e08ba68bbea4b6658ca70d4a89388c5df9030b4beff49aba9a0921cc99a3f0a`
- SHA256 test IDs: `72dbdbefb22e113b735e3e4046d93b67ce394035cdcc654a39a5d36ffc7081fb`

## Modelo y Oracle

- `alpha=2.0`, `n_buckets=5`, perfiles PEZ/TIBURON.
- Modelo: `model.json` (`PostflopRangeModel.save()`).
- Oracle: `oracle.json` (sidecar serializado desde `build(train, labels)`).
- `PostflopRangeModel.load()` NO inyecta el Oracle. Para reconstruir el
  comportamiento completo hay que cargar `oracle.json` y hacer
  `model._oracle = Oracle(deserialize_oracle(data))`.
- El modelo persistido incluye `labels`, `opp`, `cnt` y `evidence`
  (incluido `cell_distinct_hands`).

## Metricas retrospectivas (test determinista)

Estas metricas son una **nueva referencia**. No son una reproduccion ni una
comparacion directa de las metricas historicas 7.0354/6.9545, cuyo modelo fue
declarado `NO_RECUPERABLE`.

| Metrica | Valor |
|---|---:|
| `n_eval` | 282 |
| `n_hands` | 67 |
| `n_zero_post` | 0 |
| P(mano real) prior | 0.000880 |
| P(mano real) posterior | 0.000997 |
| P(mano real) baseline | 0.000880 |
| Logloss prior | 7.0360 |
| Logloss posterior | 6.9918 |
| Logloss baseline | 7.0360 |
| Mejora prior - posterior | +0.0442 |
| Mejora baseline - posterior | +0.0442 |
| Diferencia pareada media (prior - posterior) | +0.0442 |
| Diferencia pareada mediana (prior - posterior) | +0.0281 |
| IC95 bootstrap por hand_id (prior - posterior) | [-0.0082, +0.0995] |
| Observaciones con mejora | 59.57% |

Bootstrap: 1000 replicas, semilla 42, unidad
`hand_id`, orden de manos fijado con `sorted()`, IC percentil 2.5/97.5.

### Por calle

| Calle | n | P(real) prior | P(real) posterior | Logloss prior | Logloss posterior | Mejora |
|---|---:|---:|---:|---:|---:|---:|
| flop | 120 | 0.000850 | 0.000969 | 7.0699 | 7.0463 | +0.0236 |
| turn | 96 | 0.000887 | 0.000981 | 7.0282 | 6.9926 | +0.0356 |
| river | 66 | 0.000925 | 0.001071 | 6.9856 | 6.8916 | +0.0941 |

### Lectura estadistica

- La mejora descriptiva en logloss es +0.0442.
- El IC95 agrupado por `hand_id` es [-0.0082, +0.0995].
- El IC95 incluye 0: no hay evidencia suficiente al 95% en este test determinista.
- No se afirma calidad estrategica ni equivalencia con el modelo historico.

## Reconstruccion

- `all_checks_pass`: `True`.
- Modelo reconstruido desde `train_ids.json` + DB: tablas
  `True`,
  Oracle `True`,
  `prob_vec` `True`.
- Modelo cargado desde `model.json` + `oracle.json`: `prob_vec`
  `True`,
  metricas `True`.

## Hashes principales

- DB: `52583d3d5afc2880db99aec97820ba43b09c6425756b49d32346e22700520303`
- Ventana 877: `4c8ed274f42e39a831b96c2597c3388449896f2b29dbfd37ba1fa0b35c52d4cd`
- Train 701: `faad04a7bb1199455a366ea6b53c5354bdbc4298354dfbc9ca67e6c69937d353`
- Test 176: `f69e2f25222c2f502578bbf7c9bfceaf08c03e702efede1feb58c780dcf59231`
- Matrices: `075bae3aa9de8f6141c5db016a397a9b34d727ffbed4b6a5512d108c27f0e5c1`
- Modelo (`model.json`): `32692af3f521ff72247c48459af85e094213083112ea19ce26824eb1e48ae0f3`
- Modelo contenido (sin meta): `851ae494c2055f5509fdb3c319e95d2049bb7d78344961a6216ea55d2574613f`
- Oracle (`oracle.json`): `7c05fa2effcd57f1e7808b04e5e4399588de95cc39b31098c0269433b2b54c23`
- Oracle contenido: `07ed911a65638d55742ee3c486d09434b90701d856a8ea330d8d2f4ef7422bb7`
- Metricas (`metrics.json`): `54de3cdb7ada7f23ba0528212432556ee22db6d88585c0a2d89d5f945afb971b`
- Manifiesto (`manifest.json`): `f566e5d8634286bdf7965fc9ddd7790cc0cf7a73ac31cc7836459f3bd94b5845`
- Manifiesto sidecar: `manifest.sha256`

## Entorno

- Python: 3.11.9
- NumPy: 2.4.6
- Plataforma: Windows-10-10.0.26200-SP0
- `PYTHONHASHSEED`: `0`
- `PYTHONDONTWRITEBYTECODE`: `1`
- Git HEAD: `f6c94417cac5d119cbd03b8e31210d0761cb2c48`; arbol sucio: `True`.

## Evaluacion temporal

**No ejecutada.** Las 84 manos `H_1375`-`H_1458` quedan fuera de
entrenamiento y seleccion. Cualquier mano nueva tambien quedara fuera. Se
requiere autorizacion explicita antes de ejecutar la evaluacion temporal.

## Restricciones respetadas

- Live no activado.
- `MULTIWAY_SOPORTADO=False`.
- No se modificaron matrices ni datos existentes.
- No se hicieron commits ni push.
- Cambios pendientes preservados.
- No se iniciaron ajustes adicionales del modelo.

## Artefactos

- `generar_referencia.py`: generador reproducible.
- `split.json`, `train_ids.json`, `test_ids.json`, `.txt`.
- `model.json`, `oracle.json`.
- `metrics.json`, `observations.json`.
- `reconstruction_check.json`.
- `manifest.json`, `manifest.sha256`, `HASHES.txt`.
- `INFORME_REPRODUCIBILIDAD.md` (este informe).
