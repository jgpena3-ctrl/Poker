"""Evaluación temporal del rango posterior (plantilla).

Uso futuro:
  1. Congelar el modelo (ver FREEZE_MANIFEST abajo).
  2. Recoger observaciones nuevas sin usar sus showdowns.
  3. Ejecutar este script con las nuevas manos.
  4. Comparar posterior vs prior y baseline sobre manos reveladas.

No modifica datos ni modelos. Solo lectura y evaluación.
"""
import os, sys, random, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from motor.learn import load_hands
from motor.observations import extract_hands
from motor.postflop_ranges import PostflopRangeModel
from motor.profile import Profiles
from motor.cards import card_id
from motor.mw_ranges import N_COMBOS, COMBO0, COMBO1
from motor.hu_range_contracts import EstimatedRange

FREEZE_MANIFEST = {
    'model': 'PostflopRangeModel',
    'alpha': 2.0,
    'n_buckets': 5,
    'profiles': ['PEZ', 'TIBURON'],
    'prior_source': 'Oracle (por facing / población)',
    'likelihood': 'prob_vec(profile, street, facing, board, action)',
    'split': 'by hand_id, 80/20, seed=42',
    'evaluated_holdout': 'consumed (286 obs, 69 hands)',
    'note': 'No reutilizar este holdout como validación independiente.',
}

# Reuse the audit logic from auditar_calidad_rango_posterior.py
# (imported dynamically to avoid duplication)
import importlib.util
spec = importlib.util.spec_from_file_location(
    'audit', os.path.join(os.path.dirname(__file__),
                          'auditar_calidad_rango_posterior.py'))
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def main():
    print('FREEZE MANIFEST:')
    print(json.dumps(FREEZE_MANIFEST, indent=2, ensure_ascii=False))
    print()
    print('Para evaluación temporal, proporcionar nuevas manos en data/hands_db.jsonl')
    print('y ejecutar: python tools/auditar_calidad_rango_posterior.py')
    print('Los resultados deben compararse contra los valores congelados:')
    print('  prior logloss: 7.0354, posterior logloss: 6.9545')
    print('  prior P(real): 0.000881, posterior P(real): 0.001013')
    print('  CI95 diff: [0.0386, 0.1228]')


if __name__ == '__main__':
    main()
