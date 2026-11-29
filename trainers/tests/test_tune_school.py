# trainers/tests/test_tune_school.py
"""
Copyright (C) 2024-2026 by the CAM-AI team, info@cam-ai.de
More information and complete source: https://github.com/ludgerh/cam-ai
This program is free software; you can redistribute it and/or
modify it under the terms of the GNU General Public License
as published by the Free Software Foundation; either version 3
of the License, or (at your option) any later version.
This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
See the GNU General Public License for more details.
You should have received a copy of the GNU General Public License
along with this program; if not, write to the Free Software
Foundation, Inc., 59 Temple Place - Suite 330, Boston, MA  02111-1307, USA.
"""

# Grid and result handling of the tune_school command. No DB, no training.

import csv
import os
from tempfile import TemporaryDirectory
from django.test import SimpleTestCase
from trainers.management.commands.tune_school import (
  build_grid, combo_key, row_combo, summarize, run_name, append_result,
  read_results, RESULT_FIELDS,
)

def result_row(gamma_min, aug, repeat, errors, val_bce, status = 'Done',
    lr_max = '0.0001'):
  return({
    'gamma_min' : str(gamma_min), 'gamma_step' : '0', 'gamma_max' : str(gamma_min),
    'aug' : str(aug), 'lr_max' : lr_max, 'repeat' : str(repeat), 'status' : status,
    'val_errors' : str(errors), 'val_bce' : str(val_bce), 'minutes' : '90',
  })

class BuildGridTest(SimpleTestCase):

  def test_full_product(self):
    grid = build_grid([0.0, 1.0], [0.5], [3.0], [0.2, 0.3], [1e-4])
    self.assertEqual(grid, [
      (0.0, 0.5, 3.0, 0.2, 1e-4, 0.5), (0.0, 0.5, 3.0, 0.3, 1e-4, 0.5),
      (1.0, 0.5, 3.0, 0.2, 1e-4, 0.5), (1.0, 0.5, 3.0, 0.3, 1e-4, 0.5),
    ])

  def test_lr_max_values(self):
    grid = build_grid([0.0], [0.0], [0.0], [0.0], [3.1623e-4, 1e-4, 1e-6])
    self.assertEqual(grid, [
      (0.0, 0.0, 0.0, 0.0, 3.1623e-4, 0.5),
      (0.0, 0.0, 0.0, 0.0, 1e-4, 0.5),
      (0.0, 0.0, 0.0, 0.0, 1e-6, 0.5),
    ])

  def test_lr_step_values(self):
    grid = build_grid([0.0], [0.0], [0.0], [0.0], [1e-4], [0.5, 0.25])
    self.assertEqual(grid, [
      (0.0, 0.0, 0.0, 0.0, 1e-4, 0.5),
      (0.0, 0.0, 0.0, 0.0, 1e-4, 0.25),
    ])

  def test_step_zero_ignores_max(self):
    grid = build_grid([0.0], [0.0], [2.0, 3.0], [0.3], [1e-4])
    self.assertEqual(grid, [(0.0, 0.0, 0.0, 0.3, 1e-4, 0.5)])

  def test_max_not_above_min_is_constant(self):
    grid = build_grid([3.0], [0.5], [3.0], [0.3], [1e-4])
    self.assertEqual(grid, [(3.0, 0.0, 3.0, 0.3, 1e-4, 0.5)])

  def test_default_grid_size(self):
    grid = build_grid([0.0, 1.0, 2.0], [0.0, 0.5], [3.0], [0.2, 0.3, 0.5],
      [1e-4])
    self.assertEqual(len(grid), 18)
    self.assertEqual(len(set(grid)), 18)

class ComboKeyTest(SimpleTestCase):

  def test_float_formatting_matches_csv(self):
    # The key from the grid must match the one read back from results.csv
    self.assertEqual(combo_key((0.0, 0.5, 3.0, 0.3, 3.1623e-5, 0.5), 2),
      combo_key(row_combo(result_row(0, 0.3, 2, 4, 0.002, lr_max = '3.1623e-05')
        | {'gamma_step' : '0.5', 'gamma_max' : '3'}, 1e-4), 2))

  def test_old_results_without_lr_max(self):
    row = result_row(0, 0.3, 1, 4, 0.002)
    del row['lr_max']
    self.assertEqual(row_combo(row, 1e-4), (0.0, 0.0, 0.0, 0.3, 1e-4, 0.5))

  def test_lr_step_from_csv(self):
    row = result_row(0, 0.3, 1, 4, 0.002) | {'lr_step' : '0.25'}
    self.assertEqual(row_combo(row, 1e-4), (0.0, 0.0, 0.0, 0.3, 1e-4, 0.25))
    self.assertEqual(combo_key((0.0, 0.0, 0.0, 0.3, 1e-4, 0.25), 1),
      combo_key(row_combo(row, 1e-4), 1))

class RunNameTest(SimpleTestCase):

  def test_default_step_keeps_old_name(self):
    self.assertEqual(run_name((0.0, 0.0, 0.0, 0.0, 1e-4, 0.5), 2),
      'g0-0-0_a0_l0.0001_r2')

  def test_other_step_in_name(self):
    self.assertEqual(run_name((0.0, 0.0, 0.0, 0.0, 1e-4, 0.25), 1),
      'g0-0-0_a0_l0.0001_s0.25_r1')

class AppendResultTest(SimpleTestCase):

  def new_row(self, repeat):
    return({key : '' for key in RESULT_FIELDS} | result_row(0, 0, repeat, 14,
      0.0013) | {'lr_step' : '0.25'})

  def test_new_file(self):
    with TemporaryDirectory() as tmp:
      filename = os.path.join(tmp, 'results.csv')
      append_result(filename, self.new_row(1), 1e-4)
      append_result(filename, self.new_row(2), 1e-4)
      rows = read_results(filename)
    self.assertEqual([row['repeat'] for row in rows], ['1', '2'])
    self.assertEqual(list(rows[0].keys()), RESULT_FIELDS)

  def test_old_header_is_rewritten(self):
    # results.csv from before lr_max and lr_step were columns
    old_fields = [field for field in RESULT_FIELDS
      if field not in ('lr_max', 'lr_step')]
    with TemporaryDirectory() as tmp:
      filename = os.path.join(tmp, 'results.csv')
      with open(filename, 'w', newline = '') as f:
        writer = csv.DictWriter(f, fieldnames = old_fields,
          extrasaction = 'ignore')
        writer.writeheader()
        writer.writerow({key : '' for key in old_fields}
          | result_row(0, 0, 1, 15, 0.0012))
      append_result(filename, self.new_row(1), 3.1623e-5)
      rows = read_results(filename)
    self.assertEqual(list(rows[0].keys()), RESULT_FIELDS)
    self.assertEqual(row_combo(rows[0], 1e-4),
      (0.0, 0.0, 0.0, 0.0, 3.1623e-5, 0.5))
    self.assertEqual(row_combo(rows[1], 1e-4),
      (0.0, 0.0, 0.0, 0.0, 1e-4, 0.25))

class SummarizeTest(SimpleTestCase):

  def test_sorted_by_errors_then_bce(self):
    summary = summarize([
      result_row(0, 0.3, 1, 4, 0.0020),
      result_row(0, 0.3, 2, 6, 0.0022),
      result_row(1, 0.3, 1, 5, 0.0030),
      result_row(1, 0.3, 2, 5, 0.0026),
      result_row(2, 0.3, 1, 5, 0.0040),
      result_row(2, 0.3, 2, 5, 0.0041),
    ], 1e-4)
    self.assertEqual([item['combo'][0] for item in summary], [0.0, 1.0, 2.0])
    self.assertEqual(summary[0]['errors_mean'], 5)
    self.assertEqual((summary[0]['errors_min'], summary[0]['errors_max']), (4, 6))
    self.assertAlmostEqual(summary[1]['val_bce_mean'], 0.0028)

  def test_failed_runs_are_ignored(self):
    summary = summarize([
      result_row(0, 0.3, 1, 4, 0.0020),
      result_row(0, 0.3, 2, 0, 0.0, status = 'Stopped'),
    ], 1e-4)
    self.assertEqual(summary[0]['runs'], 1)

  def test_lr_max_separates_combos(self):
    summary = summarize([
      result_row(0, 0.3, 1, 4, 0.0020, lr_max = '1e-05'),
      result_row(0, 0.3, 1, 6, 0.0020),
    ], 1e-4)
    self.assertEqual([item['combo'][4] for item in summary], [1e-5, 1e-4])

  def test_lr_step_separates_combos(self):
    summary = summarize([
      result_row(0, 0.3, 1, 4, 0.0020) | {'lr_step' : '0.25'},
      result_row(0, 0.3, 1, 6, 0.0020),
    ], 1e-4)
    self.assertEqual([item['combo'][5] for item in summary], [0.25, 0.5])
