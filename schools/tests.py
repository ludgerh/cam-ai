# schools/tests.py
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

import os
import json
import asyncio
import numpy as np
import cv2 as cv
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from asgiref.sync import async_to_sync
from django.test import SimpleTestCase, TestCase
from schools.c_schools import frame_path
from schools import consumers
from trainers.models import trainframe

class frame_path_test(SimpleTestCase):

  def setUp(self):
    self.tempdir = TemporaryDirectory()
    self.schoolline = SimpleNamespace(
      dir = self.tempdir.name + '/',
      model_xin = 300,
      model_yin = 200,
    )

  def tearDown(self):
    self.tempdir.cleanup()

  def make_file(self, filepath):
    os.makedirs(os.path.dirname(filepath), exist_ok = True)
    with open(filepath, 'wb') as f:
      f.write(b'x')

  def test_original_frame(self):
    framepath = self.schoolline.dir + 'frames/sub/img.bmp'
    self.make_file(framepath)
    self.make_file(self.schoolline.dir + 'coded/300x200/sub/img.cod')
    self.assertEqual(frame_path(self.schoolline, 'sub/img.bmp'), framepath)

  def test_coded_only(self):
    # Coded copy is taken from the directory of the model input size
    self.assertEqual(
      frame_path(self.schoolline, 'sub/img.bmp'),
      self.schoolline.dir + 'coded/300x200/sub/img.cod',
    )


class fake_tf_worker():

  def __init__(self, answer = True):
    self.answer = answer
    self.out = None

  async def ask_pred(self, school, image_list, tf_w_index):
    if self.answer and image_list:
      self.out = np.full((len(image_list), 10), 0.75)

  async def outqueue_empty(self, userindex):
    return(self.out is None)

  async def get_from_outqueue(self, userindex, timeout = None):
    result = self.out
    self.out = None
    return(result)


class predictions_from_tfw_test(SimpleTestCase):

  def setUp(self):
    self.tempdir = TemporaryDirectory()
    self.schoolline = SimpleNamespace(last_fit = 7)
    consumers.schooldbutil.school_lines[999] = self.schoolline
    consumers.schooldbutil.cache_dict['school'].clear()
    good = np.zeros((20, 20, 3), dtype = np.uint8)
    cv.imwrite(self.tempdir.name + '/good.jpg', good)
    with open(self.tempdir.name + '/bad.jpg', 'wb') as f:
      f.write(b'no image')
    self.names = {1 : 'good.jpg', 2 : 'bad.jpg', 3 : 'missing.jpg'}

  def tearDown(self):
    consumers.schooldbutil.school_lines.pop(999, None)
    consumers.schooldbutil.cache_dict['school'].clear()
    self.tempdir.cleanup()

  async def fake_aget(self, id):
    if id not in self.names:
      raise trainframe.DoesNotExist()
    return(SimpleNamespace(id = id, name = self.names[id], last_fit = 0))

  def run_predictions(self, tf_worker, idx_list):
    consumer = consumers.schooldbutil()
    consumer.tf_worker = tf_worker
    consumer.tf_w_index = 0
    frames = [{'idx' : idx} for idx in idx_list]
    with (
      patch.object(trainframe.objects, 'aget', self.fake_aget),
      patch.object(consumers, 'frame_path',
        lambda school, name: self.tempdir.name + '/' + name),
      patch.object(consumers, 'PRED_TIMEOUT', 0.01),
    ):
      async_to_sync(consumer.predictions_from_tfw)(frames, 999, False)
    return({item['idx'] : item['prediction'] for item in frames})

  def test_unreadable_frames(self):
    # Corrupt, missing and deleted frames get None, the others a prediction
    result = self.run_predictions(fake_tf_worker(), [2, 1, 3, 4])
    self.assertEqual(result[1], [0.75] * 10)
    self.assertIsNone(result[2])
    self.assertIsNone(result[3])
    self.assertIsNone(result[4])

  def test_worker_no_answer(self):
    # The request returns without predictions instead of waiting forever
    result = self.run_predictions(fake_tf_worker(answer = False), [1])
    self.assertIsNone(result[1])

class image_counts_test(TestCase):

  def make_frame(self, school_nr, deleted = False):
    from django.utils import timezone
    classes = {'c' + str(i) : 0 for i in range(10)}
    trainframe.objects.create(school = school_nr, deleted = deleted,
      made = timezone.now(), name = 'x.bmp', code = 'NE', checked = 1, **classes)

  def test_counts(self):
    from schools.image_counts import add_image_counts
    self.make_frame(1)
    self.make_frame(1)
    self.make_frame(1, deleted = True)
    self.make_frame(2)
    schoollist = [SimpleNamespace(id = 1), SimpleNamespace(id = 2),
      SimpleNamespace(id = 3)]
    self.assertIs(add_image_counts(schoollist), schoollist)
    self.assertEqual([item.all_images for item in schoollist], [2, 1, 0])


class checkall_deleteall_test(TestCase):

  def make_frame(self, school_nr, **kwargs):
    from django.utils import timezone
    fields = {'c' + str(i) : 0 for i in range(10)}
    fields.update(kwargs)
    return(trainframe.objects.create(school = school_nr, made = timezone.now(),
      name = 'x.bmp', code = 'NE', checked = 0, **fields))

  def send_command(self, command, school_nr, ids):
    consumer = consumers.schooldbutil()
    user = SimpleNamespace(is_superuser = True, is_authenticated = True)
    consumer.scope = {'user' : user}
    consumer.user = user
    sent = []
    async def fake_send(data):
      sent.append(json.loads(data))
    consumer.send = fake_send
    text_data = json.dumps({'tracker' : 1, 'data' : {
      'command' : command, 'school' : school_nr, 'ids' : ids}})
    async def no_op():
      pass
    with (
      patch.object(consumers, 'aclose_old_connections', no_op),
      patch.object(consumers, 'access', SimpleNamespace(check_async = (
        lambda *args: asyncio.sleep(0, result = True)))),
    ):
      async_to_sync(consumer.receive)(text_data)
    return(sent)

  def test_checkall_ids(self):
    # Ids out of order and tags changed after drawing: all listed frames are
    # checked, the others and frames of other schools are not
    frames = [self.make_frame(5) for i in range(4)]
    other = self.make_frame(6)
    frames[2].c3 = 1
    frames[2].save()
    ids = [frames[2].id, frames[0].id, other.id]
    sent = self.send_command('checkall', 5, ids)
    self.assertEqual(sent, [{'tracker' : 1, 'data' : 'OK'}])
    checked = {item.id : item.checked for item in trainframe.objects.all()}
    self.assertEqual(checked[frames[0].id], 1)
    self.assertEqual(checked[frames[1].id], 0)
    self.assertEqual(checked[frames[2].id], 1)
    self.assertEqual(checked[frames[3].id], 0)
    self.assertEqual(checked[other.id], 0)

  def test_deleteall_ids(self):
    frames = [self.make_frame(5) for i in range(3)]
    sent = self.send_command('deleteall', 5, [frames[2].id, frames[0].id])
    self.assertEqual(sent, [{'tracker' : 1, 'data' : 'OK'}])
    deleted = {item.id : item.deleted for item in trainframe.objects.all()}
    self.assertEqual(deleted,
      {frames[0].id : True, frames[1].id : False, frames[2].id : True})

class getbmp_token_test(TestCase):
  """Frame links without login, as sent by alarm plugins and alarm mails."""

  def setUp(self):
    from datetime import timedelta
    from django.contrib.auth.models import User
    from django.utils import timezone
    from streams.models import stream
    from eventers.models import event, event_frame
    from tools.tokens import maketoken
    self.timedelta = timedelta
    self.timezone = timezone
    self.tempdir = TemporaryDirectory()
    user = User.objects.create(username = 'tester')
    mystream = stream.objects.create(name = 'one', creator = user)
    self.event = event.objects.create(camera = mystream)
    self.frame = event_frame.objects.create(event = self.event, name = 'img.bmp')
    image = np.zeros((10, 20, 3), np.uint8)
    with open(os.path.join(self.tempdir.name, 'img.bmp'), 'wb') as f:
      f.write(cv.imencode('.bmp', image)[1].tobytes())
    self.maketoken = maketoken
    # getbmp() closes the connection, which would break the test transaction
    self.patches = [
      patch('schools.views.connection'),
      patch('schools.views.schoolframespath', self.tempdir.name + '/'),
    ]
    for item in self.patches:
      item.start()

  def tearDown(self):
    for item in self.patches:
      item.stop()
    self.tempdir.cleanup()

  def make_token(self, cat, age_days = 0):
    from tools.models import token
    mytoken = self.maketoken(cat, self.event.id)
    token.objects.filter(id = mytoken[0]).update(
      made = self.timezone.now() - self.timedelta(days = age_days))
    return(mytoken)

  def get(self, mytoken, framenr = None):
    from django.contrib.auth.models import AnonymousUser
    from django.test import RequestFactory
    from schools.views import getbmp
    request = RequestFactory().get('/')
    request.user = AnonymousUser()
    framenr = self.frame.id if framenr is None else framenr
    return(getbmp(request, 0, framenr, 2, 0, 0, 0, mytoken[0], mytoken[1]))

  def test_valid_evt_token(self):
    response = self.get(self.make_token('EVT', 29))
    self.assertEqual(response.status_code, 200)
    self.assertEqual(response['Content-Type'], 'image/bmp')

  def test_expired_evt_token(self):
    self.assertEqual(self.get(self.make_token('EVT', 31)).status_code, 410)

  def test_evr_token_does_not_expire(self):
    # Links in alarm mails keep working
    self.assertEqual(self.get(self.make_token('EVR', 400)).status_code, 200)

  def test_wrong_password(self):
    mytoken = self.make_token('EVT')
    self.assertEqual(self.get((mytoken[0], 'wrong')).status_code, 403)

  def test_token_of_other_event(self):
    from eventers.models import event
    from tools.tokens import maketoken
    other = event.objects.create(camera = self.event.camera)
    self.assertEqual(self.get(maketoken('EVT', other.id)).status_code, 403)

  def test_deleted_frame(self):
    mytoken = self.make_token('EVT')
    self.frame.delete()
    self.assertEqual(self.get(mytoken).status_code, 410)
    self.assertEqual(self.get((mytoken[0], 'wrong')).status_code, 403)

  def test_missing_file(self):
    os.remove(os.path.join(self.tempdir.name, 'img.bmp'))
    self.assertEqual(self.get(self.make_token('EVT')).status_code, 410)
