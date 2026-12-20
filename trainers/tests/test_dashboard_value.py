# trainers/tests/test_dashboard_value.py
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

# Level 1: conversion of training dashboard values to school fields.
# No DB access.

from django.test import SimpleTestCase
from trainers.consumers import dashboard_value, DASHBOARD_ITEMS

class dashboard_value_test(SimpleTestCase):

  def test_float_from_string(self):
    self.assertEqual(dashboard_value('model_image_augmentation', '0.2'), 0.2)
    self.assertEqual(dashboard_value('l_rate_min', '1e-7'), 1e-7)

  def test_float_invalid(self):
    # An invalid entry in a number field reaches the server as '' or with
    # a comma. Both must be reported, not dropped silently.
    for value in ('', '0,2', 'abc', 'nan', 'inf', None, True):
      with self.assertRaises(ValueError, msg = repr(value)):
        dashboard_value('model_image_augmentation', value)

  def test_integer_rounded(self):
    self.assertEqual(dashboard_value('early_stop_patience', '12.4'), 12)
    self.assertEqual(dashboard_value('model_finetuning', '-2'), -2)
    self.assertEqual(dashboard_value('trigger', '500'), 500)
    self.assertIsInstance(dashboard_value('model_xin', 224), int)

  def test_integer_invalid(self):
    with self.assertRaises(ValueError):
      dashboard_value('trigger', '')

  def test_boolean(self):
    self.assertIs(dashboard_value('donate_pics', True), True)
    self.assertIs(dashboard_value('load_last_model', False), False)
    with self.assertRaises(ValueError):
      dashboard_value('donate_pics', 'yes')

  def test_text(self):
    self.assertEqual(
      dashboard_value('model_train_type', 'efficientnetv2-b2'),
      'efficientnetv2-b2',
    )

  def test_all_items_known(self):
    # Every dashboard item must be a field of the school
    for item in DASHBOARD_ITEMS:
      dashboard_value(item, True if item in {
        'ignore_checked', 'donate_pics', 'load_last_model', 'save_new_model',
      } else '1')
