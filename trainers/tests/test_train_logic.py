# trainers/tests/test_train_logic.py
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

# Level 1: pure training logic from the GPU plugin. No DB, no GPU, no redis.
# The plugin is not part of the repository, so the tests skip without it.

from unittest import skipIf
from unittest.mock import MagicMock, patch
from django.test import SimpleTestCase

try:
  from plugins.train_worker_gpu.train_worker_gpu import (
    quantize_lr, is_better_score, next_stage_gamma, next_finetuning,
    stage_start_lr, train_schedule, MyCallback,
    OVERFIT_BOTH_FALLING, OVERFIT_BOTH_RISING, OVERFIT_POSITIVE,
    OVERFIT_NEGATIVE, OVERFIT_SHORT, PHASE_START, PHASE_MAIN, PHASE_FINAL,
    AUG_TRIAL_WINDOWS,
  )
  plugin_missing = False
except ImportError:
  plugin_missing = True

PATIENCE = 8

def filled_schedule(bce_list, val_bce_list):
  s = train_schedule(patience = PATIENCE)
  for bce, val_bce in zip(bce_list, val_bce_list):
    s.next_values(bce, val_bce)
  return(s)

def falling(n = PATIENCE):
  return([1.0 - i * 0.1 for i in range(n)])

def rising(n = PATIENCE):
  return([0.2 + i * 0.1 for i in range(n)])

@skipIf(plugin_missing, 'plugins/train_worker_gpu not installed')
class QuantizeLrTest(SimpleTestCase):

  def test_powers_of_ten_unchanged(self):
    for lr in (1e-7, 1e-6, 1e-4, 1e-2, 1.0):
      self.assertAlmostEqual(quantize_lr(lr), lr)

  def test_half_steps(self):
    self.assertAlmostEqual(quantize_lr(3e-4), 10 ** -3.5)
    self.assertAlmostEqual(quantize_lr(2e-4), 10 ** -3.5)
    self.assertAlmostEqual(quantize_lr(1.5e-4), 1e-4)

  @patch('plugins.train_worker_gpu.train_worker_gpu.LR_STEP_EXP', 0.25)
  def test_quarter_steps(self):
    # tune_school --lr-step 0.25: four steps per decade
    self.assertAlmostEqual(quantize_lr(1e-4 / 10 ** 0.25), 10 ** -4.25)
    self.assertAlmostEqual(quantize_lr(10 ** -4.25 / 10 ** 0.25), 10 ** -4.5)
    self.assertAlmostEqual(quantize_lr(1.5e-4), 10 ** -3.75)
    self.assertAlmostEqual(quantize_lr(1e-6), 1e-6)

  @patch('plugins.train_worker_gpu.train_worker_gpu.LR_STEP_EXP', 1.0)
  def test_full_steps(self):
    self.assertAlmostEqual(quantize_lr(1e-4 / 10.0), 1e-5)
    self.assertAlmostEqual(quantize_lr(2e-4), 1e-4)
    self.assertAlmostEqual(quantize_lr(5e-4), 1e-3)

  def test_zero(self):
    self.assertEqual(quantize_lr(0.0), 0.0)

  def test_negative_raises(self):
    with self.assertRaises(ValueError):
      quantize_lr(-1e-4)

@skipIf(plugin_missing, 'plugins/train_worker_gpu not installed')
class IsBetterScoreTest(SimpleTestCase):

  def test_fewer_errors_wins_regardless_of_bce(self):
    self.assertTrue(is_better_score(2, 0.9, 0.0, 3, 0.1, 0.0))
    self.assertFalse(is_better_score(3, 0.1, 0.0, 2, 0.9, 0.0))

  def test_bce_breaks_tie_with_same_gamma(self):
    self.assertTrue(is_better_score(2, 0.1, 1.0, 2, 0.2, 1.0))
    self.assertFalse(is_better_score(2, 0.2, 1.0, 2, 0.1, 1.0))

  def test_equal_is_not_better(self):
    self.assertFalse(is_better_score(2, 0.1, 1.0, 2, 0.1, 1.0))

  def test_margin(self):
    # 1 % better, but 2 % are required
    self.assertFalse(is_better_score(2, 0.099, 1.0, 2, 0.1, 1.0, margin = 0.02))
    self.assertTrue(is_better_score(2, 0.097, 1.0, 2, 0.1, 1.0, margin = 0.02))

  def test_tie_across_gammas_newer_wins(self):
    self.assertTrue(is_better_score(2, 0.9, 1.5, 2, 0.1, 1.0))

@skipIf(plugin_missing, 'plugins/train_worker_gpu not installed')
class NextStageGammaTest(SimpleTestCase):

  def test_raise_on_remaining_errors(self):
    self.assertEqual(next_stage_gamma(0.0, 0.0, 0.5, 3.0, recent_errors = 1), 0.5)

  def test_raise_from_current_gamma(self):
    gamma = 0.0
    ramp = []
    for i in range(8):
      gamma = next_stage_gamma(gamma, 0.0, 0.5, 3.0, recent_errors = 2)
      ramp.append(gamma)
    self.assertEqual(ramp, [0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.0, 3.0])

  def test_zero_step_keeps_gamma(self):
    self.assertEqual(next_stage_gamma(0.0, 0.0, 0.0, 0.0, recent_errors = 5), 0.0)

  def test_capped_at_max(self):
    self.assertEqual(next_stage_gamma(2.5, 2.5, 1.0, 3.0, recent_errors = 4), 3.0)

  def test_keep_without_errors(self):
    self.assertEqual(next_stage_gamma(1.0, 0.0, 0.5, 3.0, recent_errors = 0), 1.0)

  def test_never_below_min(self):
    self.assertEqual(next_stage_gamma(0.0, 1.0, 0.5, 3.0, recent_errors = 0), 1.0)

@skipIf(plugin_missing, 'plugins/train_worker_gpu not installed')
class NextFinetuningTest(SimpleTestCase):

  def test_stages_efficientnetv2_b0(self):
    stages = [0]
    while stages[-1] < 349:
      stages.append(next_finetuning(stages[-1], 349))
    self.assertEqual(stages, [0, 10, 87, 349])

  def test_start_between_stages(self):
    self.assertEqual(next_finetuning(30, 349), 87)

  def test_small_model(self):
    self.assertEqual(next_finetuning(0, 10), 1)
    self.assertEqual(next_finetuning(1, 10), 2)

  def test_never_above_total(self):
    self.assertEqual(next_finetuning(349, 349), 349)

@skipIf(plugin_missing, 'plugins/train_worker_gpu not installed')
class StageStartLrTest(SimpleTestCase):

  def test_falls_with_stage_count(self):
    self.assertAlmostEqual(stage_start_lr(1e-4, 1e-6, 1), 10 ** -4.5)
    self.assertAlmostEqual(stage_start_lr(1e-4, 1e-6, 2), 1e-5)

  def test_floor(self):
    self.assertAlmostEqual(stage_start_lr(1e-4, 1e-6, 4), 10 ** -5.5)

  def test_never_above_max(self):
    # The floor (10^-5.5) and the target must not override a lower maximum
    self.assertAlmostEqual(stage_start_lr(1e-6, 1e-6, 1), 1e-6)
    self.assertAlmostEqual(stage_start_lr(1e-6, 1e-5, 3), 1e-6)

@skipIf(plugin_missing, 'plugins/train_worker_gpu not installed')
class TrainScheduleTest(SimpleTestCase):

  def test_short_history(self):
    s = filled_schedule(falling(PATIENCE - 1), falling(PATIENCE - 1))
    self.assertEqual(s.check_overfit(), OVERFIT_SHORT)
    self.assertTrue(s.check_range())
    self.assertEqual(s.check_volatility(), 0.0)
    self.assertEqual(s.check_volatility_trend(), 0.0)

  def test_both_falling(self):
    s = filled_schedule(falling(), falling())
    self.assertEqual(s.check_overfit(), OVERFIT_BOTH_FALLING)

  def test_both_rising(self):
    s = filled_schedule(rising(), rising())
    self.assertEqual(s.check_overfit(), OVERFIT_BOTH_RISING)

  def test_overfit_train_falls_val_rises(self):
    s = filled_schedule(falling(), rising())
    self.assertEqual(s.check_overfit(), OVERFIT_POSITIVE)

  def test_train_rises_val_falls(self):
    s = filled_schedule(rising(), falling())
    self.assertEqual(s.check_overfit(), OVERFIT_NEGATIVE)

  def test_check_underfit(self):
    # Levels, not trends: training BCE at or above val BCE
    low = [0.1] * PATIENCE
    high = [0.2] * PATIENCE
    self.assertTrue(filled_schedule(high, low).check_underfit())
    self.assertTrue(filled_schedule(low, low).check_underfit())
    self.assertFalse(filled_schedule(low, high).check_underfit())
    s = filled_schedule(high[1:], low[1:])
    self.assertFalse(s.check_underfit())

  def test_underfit_ratio_ignores_val_spikes(self):
    val_bce = [0.1] * PATIENCE
    val_bce[3] = 3.0
    s = filled_schedule([0.2] * PATIENCE, val_bce)
    self.assertAlmostEqual(s.underfit_ratio(), 2.0)
    self.assertTrue(s.check_underfit())
    self.assertEqual(train_schedule(patience = PATIENCE).underfit_ratio(), 0.0)

  def test_history_limited_to_patience(self):
    s = filled_schedule(falling(PATIENCE * 2), falling(PATIENCE * 2))
    self.assertEqual(len(s.val_bce_history), PATIENCE)
    self.assertEqual(len(s.bce_history), PATIENCE)
    self.assertEqual(s.count_since_reset, PATIENCE * 2)

  def test_check_range(self):
    self.assertTrue(filled_schedule(falling(), falling()).check_range())
    flat = [0.5] * PATIENCE
    self.assertFalse(filled_schedule(flat, flat).check_range())

  def test_average(self):
    s = train_schedule(patience = PATIENCE)
    self.assertEqual(s.check_average(), 0.0)
    s.next_values(0.5, 0.4)
    s.next_values(0.5, 0.2)
    self.assertAlmostEqual(s.check_average(), 0.3)

  def test_set_phase_resets_history(self):
    s = filled_schedule(falling(), falling())
    s.set_phase(1)
    self.assertEqual(s.phase, 1)
    self.assertEqual(s.val_bce_history, [])
    self.assertEqual(s.count_since_reset, 0)
    s = filled_schedule(falling(), falling())
    s.set_phase(2, reset_history = False)
    self.assertEqual(len(s.val_bce_history), PATIENCE)

  def test_volatility_trend(self):
    # Steps between epochs grow from 0.01 to 0.08 -> rising volatility
    steps = [0.01 * (i + 1) for i in range(PATIENCE - 1)]
    val = [1.0]
    for step in steps:
      val.append(val[-1] - step)
    s = filled_schedule(val, val)
    self.assertGreater(s.check_volatility_trend(), 0.0)

  def test_final_done_at_lr_min(self):
    # At the minimum LR, width epochs without progress end the phase,
    # even while the range check alone would still continue
    s = train_schedule(patience = PATIENCE)
    self.assertEqual(s.width, 2)
    self.assertFalse(s.final_done(True, 1))
    self.assertTrue(s.final_done(True, 2))

  def test_final_done_above_lr_min(self):
    # Above the minimum LR only the range check counts
    s = train_schedule(patience = PATIENCE)
    self.assertFalse(s.final_done(False, 100))
    s = filled_schedule(falling(), falling())
    self.assertFalse(s.final_done(False, 100))
    s = filled_schedule(rising(), rising())
    self.assertTrue(s.final_done(False, 0))

@skipIf(plugin_missing, 'train_worker_gpu plugin not installed')
class MyCallbackStageTest(SimpleTestCase):

  def test_start_stage_keeps_global_best(self):
    # The fit record is filled from the epoch of the global best. A stage
    # without a new best must not lose it (fit was saved with epochs = 0
    # and the metrics of the last epoch).
    cb = MyCallback(MagicMock(), MagicMock(), MagicMock(), patience = 12)
    self.assertEqual(cb.nr_to_save, 0)
    cb.nr_to_save = 266
    cb.best_name = 'model_temp_266.keras'
    cb.start_stage(0.0)
    self.assertEqual(cb.nr_to_save, 266)
    self.assertEqual(cb.best_name, 'model_temp_266.keras')

@skipIf(plugin_missing, 'train_worker_gpu plugin not installed')
class MyCallbackStageBestTest(SimpleTestCase):

  def callback(self):
    cb = MyCallback(MagicMock(), MagicMock(), MagicMock(), patience = PATIENCE)
    cb.set_model(MagicMock())
    cb.current_gamma = 0.0
    return(cb)

  def test_fewer_errors_beat_lower_bce(self):
    # Fit 91 (school 43, FT 349): the final phase went back to weights with
    # 16 errors because their val_bce was 2 % lower than at 12 errors
    cb = self.callback()
    cb.model.get_weights.side_effect = ['w16', 'w12', 'w14']
    cb.current_aug = 0.0
    cb.update_stage_best(16, 0.00105)
    cb.current_aug = 0.1
    cb.update_stage_best(12, 0.00108)
    cb.current_aug = 0.0
    cb.update_stage_best(14, 0.00104)
    self.assertEqual(cb.stage_best_weights, 'w12')
    self.assertAlmostEqual(cb.stage_best_aug, 0.1)
    self.assertAlmostEqual(cb.restore_stage_best(), 0.1)
    cb.model.set_weights.assert_called_once_with('w12')

  def test_bce_breaks_tie(self):
    cb = self.callback()
    cb.model.get_weights.side_effect = ['a', 'b', 'c']
    cb.update_stage_best(12, 0.00110)
    cb.update_stage_best(12, 0.00107)
    cb.update_stage_best(12, 0.00109)
    self.assertEqual(cb.stage_best_weights, 'b')
    self.assertEqual(cb.stage_score_errors, 12)
    self.assertAlmostEqual(cb.stage_score_bce, 0.00107)

  def test_start_stage_resets_stage_best(self):
    cb = self.callback()
    cb.model.get_weights.side_effect = ['old', 'new']
    cb.update_stage_best(5, 0.001)
    cb.start_stage(0.0)
    self.assertIsNone(cb.stage_best_weights)
    cb.current_gamma = 0.0
    cb.update_stage_best(20, 0.01)
    self.assertEqual(cb.stage_best_weights, 'new')

@skipIf(plugin_missing, 'train_worker_gpu plugin not installed')
class MyCallbackAugTest(SimpleTestCase):

  def callback(self, aug, bce_list, val_bce_list, phase = PHASE_MAIN):
    cb = MyCallback(MagicMock(), MagicMock(), MagicMock(), patience = PATIENCE)
    cb.current_aug = aug
    cb.schedule = filled_schedule(bce_list, val_bce_list)
    cb.schedule.set_phase(phase, reset_history = False)
    return(cb)

  def test_lower_when_underfitting(self):
    cb = self.callback(0.6, [0.2] * PATIENCE, [0.1] * PATIENCE)
    self.assertTrue(cb.aug_lower_possible(OVERFIT_NEGATIVE))
    self.assertTrue(cb.aug_lower_possible(OVERFIT_BOTH_RISING))

  def test_no_lower_when_overfitting(self):
    cb = self.callback(0.6, [0.2] * PATIENCE, [0.1] * PATIENCE)
    self.assertFalse(cb.aug_lower_possible(OVERFIT_POSITIVE))

  def test_no_lower_without_underfit(self):
    cb = self.callback(0.6, [0.1] * PATIENCE, [0.2] * PATIENCE)
    self.assertFalse(cb.aug_lower_possible(OVERFIT_NEGATIVE))

  def test_no_lower_at_minimum(self):
    cb = self.callback(0.0, [0.2] * PATIENCE, [0.1] * PATIENCE)
    self.assertFalse(cb.aug_lower_possible(OVERFIT_NEGATIVE))
    # Rounding errors of repeated steps must not count as room to lower
    cb = self.callback(1e-17, [0.2] * PATIENCE, [0.1] * PATIENCE)
    self.assertFalse(cb.aug_lower_possible(OVERFIT_NEGATIVE))

  def test_no_lower_outside_main_phase(self):
    cb = self.callback(
      0.6, [0.2] * PATIENCE, [0.1] * PATIENCE, phase = PHASE_START)
    self.assertFalse(cb.aug_lower_possible(OVERFIT_NEGATIVE))

  def test_raise_when_train_far_below_val(self):
    # Median of falling() is 0.65, ratio 0.65 / 2.0 = 0.33
    cb = self.callback(0.1, falling(), [2.0] * PATIENCE)
    self.assertTrue(cb.aug_raise_possible())

  def test_raise_with_flat_training_bce(self):
    # Only the levels count: a flat training BCE far below the val BCE
    # (school 42, FT 349: 0.0002 vs. 0.00115) must allow a raise
    cb = self.callback(0.0, [0.0002] * PATIENCE, [0.00115] * PATIENCE)
    self.assertTrue(cb.aug_raise_possible())

  def test_no_raise_close_to_underfit(self):
    # Ratio 0.65: one more step would likely end above the val BCE
    cb = self.callback(0.1, falling(), [1.0] * PATIENCE)
    self.assertFalse(cb.aug_raise_possible())

  def test_no_raise_outside_main_phase(self):
    cb = self.callback(
      0.1, [0.0002] * PATIENCE, [0.00115] * PATIENCE, phase = PHASE_START)
    self.assertFalse(cb.aug_raise_possible())

  def test_raise_close_to_best_errors_with_risen_val_bce(self):
    # 1.1.0a, school 3: the val BCE had its minimum 0.0055 in epoch 2 and
    # was about twice that at the end of the main phase, while the errors
    # were close to their best. The val BCE minimum must not block a raise.
    cb = self.callback(0.0, [0.0001] * PATIENCE, [0.0115] * PATIENCE)
    cb.stage_errors = [190, 178, 166, 180, 184, 185, 181, 183, 186, 184]
    cb.stage_best_window_errors = 178
    self.assertTrue(cb.aug_raise_possible())

  def test_no_raise_far_from_best_window(self):
    # Window median 120, best window median of the stage 100: not close to
    # the optimum
    cb = self.callback(0.0, [0.0001] * PATIENCE, [0.01] * PATIENCE)
    cb.stage_errors = [100] * PATIENCE + [120] * PATIENCE
    cb.stage_best_window_errors = 100
    self.assertFalse(cb.aug_raise_possible())

  def test_lucky_epoch_does_not_block_raise(self):
    # 1.1.0b, school 44: a single epoch with 12 errors between 43 and 45
    # must not be the bar. The window (median 21) is close to the best
    # window median of the stage (20.5), so the raise is possible.
    cb = self.callback(0.0, [0.0001] * PATIENCE, [0.001] * PATIENCE)
    cb.stage_errors = [43, 12, 45, 21, 19, 25, 17, 14, 20, 21, 28, 22]
    cb.stage_best_errors = 12
    cb.stage_best_window_errors = 20.5
    self.assertTrue(cb.aug_raise_possible())

  def test_raise_with_error_slack_on_small_school(self):
    # Best window median 4, median 6: 4 * 1.1 alone would block, the slack
    # of two images allows the raise
    cb = self.callback(0.0, [0.0001] * PATIENCE, [0.01] * PATIENCE)
    cb.stage_errors = [6] * PATIENCE
    cb.stage_best_window_errors = 4
    self.assertTrue(cb.aug_raise_possible())
    cb.stage_errors = [7] * PATIENCE
    self.assertFalse(cb.aug_raise_possible())

@skipIf(plugin_missing, 'train_worker_gpu plugin not installed')
class MyCallbackAugCarryOverTest(SimpleTestCase):

  def test_next_stage_keeps_augmentation(self):
    # The start value from the school only applies to the first stage,
    # later stages continue with the augmentation the last one ended with
    myschool = MagicMock(model_image_augmentation = 0.6, model_gamma = 0.0)
    cb = MyCallback(MagicMock(), MagicMock(), myschool, patience = PATIENCE)
    model = MagicMock()
    cb.set_model(model)
    cb.set_params({'steps' : 10})
    cb.on_epoch_begin(0)
    self.assertAlmostEqual(cb.current_aug, 0.6)
    cb.current_aug = 0.4
    cb.start_stage(0.0)
    cb.on_epoch_begin(1)
    self.assertAlmostEqual(cb.current_aug, 0.4)
    aug_layer = model.get_layer.return_value
    aug_layer.magnitude.assign.assert_called_with(12.0)

@skipIf(plugin_missing, 'train_worker_gpu plugin not installed')
class MyCallbackMainPhaseTest(SimpleTestCase):

  def callback(self, aug, bce_list, val_bce_list, no_improve = 0):
    cb = MyCallback(MagicMock(), MagicMock(), MagicMock(), patience = PATIENCE)
    cb.set_model(MagicMock())
    cb.myschool.l_rate_min = 1e-7
    cb.current_lr = 1e-4
    cb.current_aug = aug
    cb.schedule = filled_schedule(bce_list, val_bce_list)
    cb.schedule.set_phase(PHASE_MAIN, reset_history = False)
    cb.no_improve_count = no_improve
    return(cb)

  def test_lower_before_stage_end(self):
    # Underfitting lowers the augmentation while the stage still improves.
    # Training BCE twice the val BCE halves the augmentation.
    cb = self.callback(0.8, [0.2] * PATIENCE, [0.1] * PATIENCE)
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_NEGATIVE), 0.4)
    self.assertEqual(cb.schedule.phase, PHASE_MAIN)
    self.assertEqual(cb.schedule.val_bce_history, [])
    self.assertAlmostEqual(cb.ave_before_aug_change, 0.1)

  def test_lower_at_least_one_step(self):
    cb = self.callback(0.8, [0.105] * PATIENCE, [0.1] * PATIENCE)
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_NEGATIVE), 0.7)

  def test_lower_on_grid(self):
    # 0.3 / 1.8 = 0.17 is rounded down to the 0.1 grid
    cb = self.callback(0.3, [0.18] * PATIENCE, [0.1] * PATIENCE)
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_NEGATIVE), 0.1)

  def test_lower_not_below_minimum(self):
    cb = self.callback(0.1, [0.5] * PATIENCE, [0.1] * PATIENCE)
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_NEGATIVE), 0.0)

  def test_no_lower_if_last_change_did_not_help(self):
    cb = self.callback(0.8, [0.2] * PATIENCE, [0.1] * PATIENCE)
    cb.ave_before_aug_change = 0.1
    cb.errors_before_aug_change = cb.recent_stage_errors()
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_NEGATIVE), 0.8)
    self.assertEqual(cb.schedule.phase, PHASE_MAIN)
    self.assertEqual(len(cb.schedule.val_bce_history), PATIENCE)

  def test_no_raise_before_stage_end(self):
    cb = self.callback(0.4, falling(), [0.1] * PATIENCE)
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_POSITIVE), 0.4)
    self.assertEqual(cb.schedule.phase, PHASE_MAIN)

  def test_raise_at_stage_end_with_flat_training_bce(self):
    cb = self.callback(
      0.0, [0.0002] * PATIENCE, [0.00115] * PATIENCE, no_improve = PATIENCE)
    cb.stage_errors = [16] * PATIENCE
    cb.stage_best_window_errors = 15
    cb.current_lr = 10.0 ** -4.5
    self.assertAlmostEqual(
      cb.main_phase_step(OVERFIT_BOTH_FALLING), 0.1)
    self.assertEqual(cb.schedule.phase, PHASE_MAIN)
    self.assertEqual(cb.schedule.val_bce_history, [])
    self.assertEqual(cb.aug_trial_left, AUG_TRIAL_WINDOWS * PATIENCE)
    self.assertAlmostEqual(cb.aug_raise_lr, 10.0 ** -4.5)

  def test_one_raise_per_lr_level(self):
    # School 44 (1.1.0e, run 2): four raises at 10^-4.5 in 130 epochs.
    # After a raise at one LR level the next raise needs a lower LR.
    cb = self.callback(0.1, [0.0002] * PATIENCE, [0.00115] * PATIENCE)
    cb.stage_errors = [16] * PATIENCE
    cb.stage_best_window_errors = 15
    cb.current_lr = 10.0 ** -4.5
    cb.aug_raise_lr = 10.0 ** -4.5
    self.assertFalse(cb.aug_raise_possible())
    self.assertFalse(cb.aug_raise_wanted())
    cb.current_lr = 1e-5
    self.assertTrue(cb.aug_raise_possible())

  def test_lower_does_not_count_as_raise(self):
    # Lowering the augmentation must not block a later raise at this LR
    cb = self.callback(0.8, [0.2] * PATIENCE, [0.1] * PATIENCE)
    cb.current_lr = 1e-5
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_NEGATIVE), 0.4)
    self.assertIsNone(cb.aug_raise_lr)

  def test_final_takes_augmentation_of_stage_best(self):
    # The final phase continues from the stage best weights and must use
    # the augmentation they were trained with
    cb = self.callback(
      0.4, [0.05] * PATIENCE, [0.1] * PATIENCE, no_improve = PATIENCE)
    cb.stage_best_weights = ['weights']
    cb.stage_best_aug = 0.5
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_BOTH_FALLING), 0.5)
    self.assertEqual(cb.schedule.phase, PHASE_FINAL)
    cb.model.set_weights.assert_called_once_with(['weights'])

  def test_final_without_stage_best_keeps_augmentation(self):
    cb = self.callback(
      0.4, [0.05] * PATIENCE, [0.1] * PATIENCE, no_improve = PATIENCE)
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_BOTH_FALLING), 0.4)
    self.assertEqual(cb.schedule.phase, PHASE_FINAL)

@skipIf(plugin_missing, 'train_worker_gpu plugin not installed')
class MyCallbackAugTrialTest(SimpleTestCase):

  def callback(self):
    cb = MyCallback(MagicMock(), MagicMock(), MagicMock(), patience = PATIENCE)
    cb.set_model(MagicMock())
    cb.myschool.l_rate_min = 1e-7
    cb.current_lr = 1e-6
    cb.current_aug = 0.0
    cb.schedule.set_phase(PHASE_MAIN)
    return(cb)

  def test_trial_measured_against_medians(self):
    # A single outlier epoch (14 errors) before the raise must not be the
    # bar for the trial, the median of the last window (16) is
    cb = self.callback()
    errors = [16, 17, 14, 16, 16, 17, 16, 15]
    val_bce = [0.00113, 0.00115, 0.00105, 0.00113, 0.00112, 0.00116,
      0.00113, 0.00111]
    for e, v in zip(errors, val_bce):
      cb.stage_errors.append(e)
      cb.schedule.next_values(0.0002, v)
      cb.update_progress(e, v)
    self.assertEqual(cb.progress_errors, 14)
    cb.start_aug_trial()
    self.assertEqual(cb.progress_errors, 16)
    self.assertAlmostEqual(cb.progress_bce, 0.00113)
    self.assertEqual(cb.no_improve_count, 0)
    cb.update_progress(15, 0.00118)
    self.assertEqual(cb.no_improve_count, 0)
    cb.update_progress(17, 0.00113)
    self.assertEqual(cb.no_improve_count, 1)
    cb.update_progress(17, 0.00109)
    self.assertEqual(cb.no_improve_count, 0)

  def test_no_stage_end_during_trial(self):
    cb = self.callback()
    for _ in range(PATIENCE):
      cb.schedule.next_values(0.0002, 0.00115)
    cb.stage_errors = [20] * PATIENCE  # far from the best window:
    cb.stage_best_window_errors = 10   # no further raise possible
    cb.no_improve_count = PATIENCE
    cb.aug_trial_left = 1
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_BOTH_FALLING), 0.0)
    self.assertEqual(cb.schedule.phase, PHASE_MAIN)
    cb.aug_trial_left = 0
    cb.main_phase_step(OVERFIT_BOTH_FALLING)
    self.assertEqual(cb.schedule.phase, PHASE_FINAL)

  def test_no_lr_lowering_during_trial(self):
    cb = self.callback()
    # Flat val BCE (no progress in the window) with rising volatility
    for v in [0.00115, 0.00116, 0.00115, 0.00116, 0.00110, 0.00120,
        0.00112, 0.00120]:
      cb.schedule.next_values(0.0010, v)
    cb.stage_errors = [20] * PATIENCE
    cb.stage_best_window_errors = 10
    self.assertTrue(cb.lr_lower_possible())
    cb.aug_trial_left = 3
    self.assertFalse(cb.lr_lower_possible())

  def test_lr_waits_while_raise_helps(self):
    # Raise possible (training BCE far below val BCE, errors at the best
    # window) and no augmentation change yet: augmentation goes first
    cb = self.callback()
    for v in [0.00115, 0.00116, 0.00115, 0.00116, 0.00110, 0.00120,
        0.00112, 0.00120]:
      cb.schedule.next_values(0.0001, v)
    cb.stage_errors = [20] * PATIENCE
    cb.stage_best_window_errors = 20
    self.assertTrue(cb.aug_raise_possible())
    self.assertFalse(cb.lr_lower_possible())

  def test_raise_at_once_when_it_blocks_the_lr(self):
    # School 2 on eygelshoven (1.1.0h): a wanted raise blocked the LR, but
    # the raise waited for `patience` epochs without progress, which lucky
    # new minima kept resetting (37 epochs at 1e-4). The raise comes at once.
    cb = self.callback()
    for v in [0.00115, 0.00116, 0.00115, 0.00116, 0.00110, 0.00120,
        0.00112, 0.00120]:
      cb.schedule.next_values(0.0001, v)
    cb.stage_errors = [20] * PATIENCE
    cb.stage_best_window_errors = 20
    cb.no_improve_count = 0
    self.assertTrue(cb.aug_raise_due())
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_BOTH_FALLING), 0.1)
    self.assertEqual(cb.schedule.phase, PHASE_MAIN)
    self.assertAlmostEqual(cb.aug_raise_lr, 1e-6)
    self.assertEqual(cb.aug_trial_left, AUG_TRIAL_WINDOWS * PATIENCE)

  def test_no_early_raise_while_improving(self):
    # Progress in the window: neither a raise nor a lower LR is due
    cb = self.callback()
    for v in falling():
      cb.schedule.next_values(0.0001, v)
    cb.stage_errors = [20] * PATIENCE
    cb.stage_best_window_errors = 20
    self.assertFalse(cb.aug_raise_due())
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_BOTH_FALLING), 0.0)

  def test_no_early_raise_when_raise_did_not_help(self):
    cb = self.callback()
    for v in [0.00115, 0.00116, 0.00115, 0.00116, 0.00110, 0.00120,
        0.00112, 0.00120]:
      cb.schedule.next_values(0.0001, v)
    cb.stage_errors = [20] * PATIENCE
    cb.stage_best_window_errors = 20
    cb.ave_before_aug_change = 0.00110
    cb.errors_before_aug_change = 20
    self.assertFalse(cb.aug_raise_due())
    self.assertTrue(cb.lr_lower_possible())

  def test_lr_lowered_when_raise_did_not_help(self):
    # 1.1.0c kept the LR as long as a raise was possible, which with the
    # error criterion is nearly always. Once the last change did not
    # improve the val BCE average, the LR must go down again.
    cb = self.callback()
    for v in [0.00115, 0.00116, 0.00115, 0.00116, 0.00110, 0.00120,
        0.00112, 0.00120]:
      cb.schedule.next_values(0.0001, v)
    cb.stage_errors = [20] * PATIENCE
    cb.stage_best_window_errors = 20
    cb.ave_before_aug_change = 0.00110
    cb.errors_before_aug_change = 20
    self.assertTrue(cb.aug_raise_possible())
    self.assertFalse(cb.aug_raise_wanted())
    self.assertTrue(cb.lr_lower_possible())

  def test_raise_helped_by_errors_despite_rising_val_bce(self):
    # eygelshoven, 1.1.0h .. 1.2.0: while overfitting the val BCE rose
    # (school 1: 0.044 -> 0.066) and the errors fell (3964 -> 3284). Judged
    # by the val BCE no raise ever helped and the augmentation stayed 0.1.
    cb = self.callback()
    for v in [0.00115, 0.00116, 0.00115, 0.00116, 0.00110, 0.00120,
        0.00112, 0.00120]:
      cb.schedule.next_values(0.0001, v)
    cb.stage_errors = [18] * PATIENCE
    cb.stage_best_window_errors = 18
    cb.ave_before_aug_change = 0.00090
    cb.errors_before_aug_change = 20
    self.assertTrue(cb.aug_change_helped())
    self.assertTrue(cb.aug_raise_wanted())
    self.assertFalse(cb.lr_lower_possible())

  def test_raise_did_not_help_with_more_errors(self):
    # More errors than before the change: a lower val BCE does not count
    cb = self.callback()
    cb.stage_errors = [22] * PATIENCE
    cb.ave_before_aug_change = 0.00200
    cb.errors_before_aug_change = 20
    self.assertFalse(cb.aug_change_helped())

  def test_val_bce_breaks_tie_of_errors(self):
    cb = self.callback()
    for _ in range(PATIENCE):
      cb.schedule.next_values(0.0001, 0.00115)
    cb.stage_errors = [20] * PATIENCE
    cb.errors_before_aug_change = 20
    cb.ave_before_aug_change = 0.00200
    self.assertTrue(cb.aug_change_helped())
    cb.ave_before_aug_change = 0.00110
    self.assertFalse(cb.aug_change_helped())

  def test_aug_change_stores_errors(self):
    cb = self.callback()
    for _ in range(PATIENCE):
      cb.schedule.next_values(0.0002, 0.00115)
    cb.no_improve_count = PATIENCE
    cb.stage_errors = [16] * PATIENCE
    cb.stage_best_window_errors = 15
    self.assertAlmostEqual(cb.main_phase_step(OVERFIT_BOTH_FALLING), 0.1)
    self.assertEqual(cb.errors_before_aug_change, 16)
    cb.start_stage(0.0)
    self.assertEqual(cb.errors_before_aug_change, float('inf'))

  def test_no_lr_lowering_at_minimum(self):
    cb = self.callback()
    for v in [0.00115, 0.00116, 0.00115, 0.00116, 0.00110, 0.00120,
        0.00112, 0.00120]:
      cb.schedule.next_values(0.0010, v)
    cb.stage_errors = [20] * PATIENCE
    cb.stage_best_window_errors = 10
    cb.current_lr = 1e-7
    self.assertFalse(cb.lr_lower_possible())

  def test_start_stage_ends_trial(self):
    cb = self.callback()
    cb.aug_trial_left = 5
    cb.progress_errors = 16
    cb.stage_best_window_errors = 16
    cb.aug_raise_lr = 1e-6
    cb.start_stage(0.0)
    self.assertEqual(cb.aug_trial_left, 0)
    self.assertEqual(cb.progress_errors, float('inf'))
    self.assertEqual(cb.stage_best_window_errors, float('inf'))
    self.assertIsNone(cb.aug_raise_lr)

@skipIf(plugin_missing, 'train_worker_gpu plugin not installed')
class MyCallbackFinalPhaseTest(SimpleTestCase):

  def callback(self, lr, done):
    cb = MyCallback(MagicMock(), MagicMock(), MagicMock(), patience = PATIENCE)
    model = MagicMock()
    model.stop_training = False
    cb.set_model(model)
    cb.myschool.l_rate_min = 1e-7
    cb.myschool.l_rate_target = 1e-6
    cb.current_lr = lr
    cb.no_improve_count = PATIENCE
    for _ in range(PATIENCE):
      cb.schedule.next_values(0.0002, 0.00115)
    cb.schedule.set_phase(PHASE_FINAL, reset_history = False)
    cb.schedule.final_done = MagicMock(return_value = done)
    return(cb)

  def test_stop_at_target(self):
    cb = self.callback(1e-6, True)
    self.assertAlmostEqual(cb.final_phase_step(True), 1e-6)
    self.assertTrue(cb.model.stop_training)

  def test_lower_lr_above_target(self):
    # School 1 on eygelshoven (1.1.0d) stopped at 1e-4 after 54 epochs.
    # Above the target the final phase lowers the LR instead of stopping.
    cb = self.callback(1e-4, True)
    self.assertAlmostEqual(cb.final_phase_step(True), 10.0 ** -4.5)
    self.assertFalse(cb.model.stop_training)
    self.assertEqual(cb.no_improve_count, 0)
    self.assertEqual(cb.schedule.val_bce_history, [])
    self.assertEqual(cb.schedule.phase, PHASE_FINAL)

  def test_continue_while_not_done(self):
    cb = self.callback(1e-4, False)
    self.assertAlmostEqual(cb.final_phase_step(True), 1e-4)
    self.assertFalse(cb.model.stop_training)
    self.assertEqual(len(cb.schedule.val_bce_history), PATIENCE)

@skipIf(plugin_missing, 'train_worker_gpu plugin not installed')
class MyCallbackStartPhaseTest(SimpleTestCase):

  LOGS = {
    'loss' : 0.001, 'val_loss' : 0.001, 'bce' : 0.0004, 'val_bce' : 0.0012,
    'val_errors' : 18, 'binary_accuracy' : 0.99, 'recall' : 0.99,
    'precision' : 0.99, 'val_binary_accuracy' : 0.99, 'val_recall' : 0.99,
    'val_precision' : 0.99,
  }

  def callback(self, lr):
    cb = MyCallback(MagicMock(), MagicMock(), MagicMock(), patience = PATIENCE)
    cb.set_model(MagicMock())
    cb.myschool.l_rate_min = 1e-7
    cb.myschool.l_rate_target = 1e-6
    cb.current_lr = lr
    cb.current_aug = 0.0
    cb.current_gamma = 0.0
    cb.current_finetuning = 349
    cb.starttime = 0.0
    cb.ave_before_aug_change = 0.0012
    return(cb)

  def epoch_end(self, cb):
    module = 'plugins.train_worker_gpu.train_worker_gpu.'
    with (patch(module + 'epoch'), patch(module + 'sqlconnection'),
        patch(module + 'remove')):
      cb.on_epoch_end(0, logs = self.LOGS)

  def test_best_logs_kept_for_the_fit(self):
    # The fit is finished with the metrics of the best epoch
    cb = self.callback(10.0 ** -5.5)
    for _ in range(2):
      self.epoch_end(cb)
    self.assertIsNone(cb.best_logs)
    self.epoch_end(cb)
    self.assertEqual(cb.nr_to_save, 3)
    self.assertEqual(cb.best_logs, self.LOGS)
    self.assertIsNot(cb.best_logs, self.LOGS)

  def test_at_target(self):
    # quantize_lr() gives 10^-6 with a rounding error
    self.assertTrue(self.callback(quantize_lr(1e-6)).start_phase_at_target())
    self.assertTrue(self.callback(1e-7).start_phase_at_target())
    self.assertFalse(self.callback(10.0 ** -5.5).start_phase_at_target())

  def test_only_in_start_phase(self):
    cb = self.callback(1e-6)
    cb.schedule.set_phase(PHASE_MAIN)
    self.assertFalse(cb.start_phase_at_target())

  def test_main_phase_at_target(self):
    # Fit 94 (school 42, FT 349): the start phase lowered the LR to 1e-7
    # before the augmentation could rise
    cb = self.callback(1e-6)
    for _ in range(PATIENCE - 1):
      cb.schedule.next_values(0.0004, 0.0012)
    self.epoch_end(cb)
    self.assertEqual(cb.schedule.phase, PHASE_MAIN)
    self.assertAlmostEqual(cb.current_lr, 1e-6)
    self.assertEqual(len(cb.schedule.val_bce_history), PATIENCE)
    self.assertEqual(cb.ave_before_aug_change, float('inf'))

  def test_start_phase_above_target(self):
    cb = self.callback(10.0 ** -5.5)
    self.epoch_end(cb)
    self.assertEqual(cb.schedule.phase, PHASE_START)

  def test_stalled_start_phase_goes_to_main(self):
    # School 6 on eygelshoven (1.1.0g): the start phase lowered the LR to
    # 1e-5 before the first augmentation raise. Instead of lowering the LR
    # it now hands over to the main phase at the current LR.
    cb = self.callback(1e-4)
    for _ in range(PATIENCE - 1):
      cb.schedule.next_values(0.0004, 0.0012)
    cb.lr_lower_possible = MagicMock(return_value = True)
    self.assertTrue(cb.start_phase_stalled())
    self.epoch_end(cb)
    self.assertEqual(cb.schedule.phase, PHASE_MAIN)
    self.assertAlmostEqual(cb.current_lr, 1e-4)
    self.assertEqual(len(cb.schedule.val_bce_history), PATIENCE)
    self.assertEqual(cb.ave_before_aug_change, float('inf'))

  def test_main_phase_still_lowers_lr(self):
    cb = self.callback(1e-4)
    cb.schedule.set_phase(PHASE_MAIN)
    cb.lr_lower_possible = MagicMock(return_value = True)
    self.assertFalse(cb.start_phase_stalled())
    self.epoch_end(cb)
    self.assertEqual(cb.schedule.phase, PHASE_MAIN)
    self.assertAlmostEqual(cb.current_lr, 10.0 ** -4.5)

  def test_start_phase_not_stalled(self):
    cb = self.callback(1e-4)
    cb.lr_lower_possible = MagicMock(return_value = False)
    self.assertFalse(cb.start_phase_stalled())

@skipIf(plugin_missing, 'train_worker_gpu plugin not installed')
class MyCallbackLrRaiseTest(SimpleTestCase):

  def callback(self, lr, lr_max):
    cb = MyCallback(MagicMock(), MagicMock(), MagicMock(), patience = PATIENCE)
    cb.set_model(MagicMock())
    cb.myschool.l_rate_min = 1e-7
    cb.myschool.l_rate_max = lr_max
    cb.myschool.l_rate_target = 1e-6
    cb.current_lr = lr
    cb.schedule.set_phase(PHASE_MAIN)
    cb.schedule.count_since_reset = PATIENCE * 2
    return(cb)

  def test_raise_at_target(self):
    self.assertTrue(self.callback(1e-6, 1e-4).lr_raise_possible())

  def test_no_raise_too_early(self):
    cb = self.callback(1e-6, 1e-4)
    cb.schedule.count_since_reset = PATIENCE * 2 - 1
    self.assertFalse(cb.lr_raise_possible())

  def test_no_raise_above_target(self):
    self.assertFalse(self.callback(10.0 ** -5.5, 1e-4).lr_raise_possible())

  def test_no_raise_at_max(self):
    # Maximum equal to the target: the LR went up to 10^-5.5 before.
    # quantize_lr() gives 10^-6 with a rounding error.
    self.assertFalse(self.callback(quantize_lr(1e-6), 1e-6).lr_raise_possible())
    self.assertFalse(self.callback(1e-6, 1e-6).lr_raise_possible())

  def test_raise_below_max(self):
    self.assertTrue(self.callback(1e-7, 1e-6).lr_raise_possible())

  def test_no_raise_in_final_phase(self):
    # School 25 (1.1.0i, run 3): the LR went back and forth between 10^-6
    # and 10^-6.5 in the final phase, 133 final epochs without progress
    cb = self.callback(10.0 ** -6.5, 1e-4)
    cb.schedule.set_phase(PHASE_FINAL)
    cb.schedule.count_since_reset = PATIENCE * 2
    self.assertFalse(cb.lr_raise_possible())
