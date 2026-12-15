# eventers/c_eventers.py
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


# Spawn workers re-import this module from scratch in a fresh Python process,
# so Django's app registry must be initialized before any models module is
# pulled in via tools.c_tools / streams.models / .models / etc.
import django
django.setup()
import os
import cv2 as cv
import json
import asyncio
import aiofiles
import aiofiles.os
import aioshutil
import signal
from pathlib import Path
from logging import getLogger
from signal import SIGKILL
from setproctitle import setproctitle
from collections import deque
from time import time
from multiprocessing import Process as mp_process, SimpleQueue as s_queue
from channels.db import database_sync_to_async
from django.forms.models import model_to_dict
from globals.c_globals import add_viewer
from tools.l_break import a_break_type, a_break_time, BR_SHORT, BR_MEDIUM, BR_LONG
from tools.c_tools import (
  add_record_count, 
  take_record_count, 
  add_data_count, 
  take_data_count, 
  c_buffer, 
  speedlimit, 
  speedometer, 
  hasoverlap, 
  c_convert,
)
from tf_workers.models import school
from startup.redis import my_redis as startup_redis
from schools.c_schools import get_taglist
from streams.redis import my_redis as streams_redis
from users.userinfo import afree_quota
from oneitem.shared_mem import shared_mem
from l_buffer.l_buffer import l_buffer
from viewers.c_viewers import c_viewer
from tools.l_tools import djconf, load_plugin
from tools.c_logger import alog_ini
from tools.l_sysinfo import is_raspi
from streams.models import stream
from tf_workers.c_tf_workers import tf_worker_client
from .models import evt_condition
from .redis import my_redis as eventers_redis
from .c_event import resolve_rules, c_event

_SH_MEM_ITEMS = {
    'fps_limit' : 'd',
    'margin' : 'i',
    'event_time_gap' : 'i',
    'shrink_factor' : 'd',
    'sync_factor' : 'd',
    'school' : 'i',
    'nr_of_cond_ed' : 'i',
    'last_cond_ed' : 'i',
    'aoi_xdim' : 'i',
    'aoi_ydim' : 'i',
    'x_canvas' : 'i',
}

class c_eventer():
  def __init__(self, dbline, smtp_lock, my_worker, logger):
    self.type = 'E'
    self.dbline = dbline
    self.id = dbline.id
    add_viewer((my_viewer := c_viewer(self.type, self.id, logger)))
    self.viewer = my_viewer
    streams_redis.zero_to_dev(self.type, self.id)
    streams_redis.fps_to_dev(self.type, self.id, 0.0)
    plugin_line = dbline.eve_alarm_plugin
    self.shared_mem = shared_mem(
      source_dict = _SH_MEM_ITEMS, 
    )
    self.shared_mem.write_1_meta('fps_limit', dbline.eve_fpslimit)
    self.shared_mem.write_1_meta('margin', dbline.eve_margin)
    self.shared_mem.write_1_meta('event_time_gap', dbline.eve_event_time_gap)
    self.shared_mem.write_1_meta('shrink_factor', dbline.eve_shrink_factor)
    self.shared_mem.write_1_meta('sync_factor', dbline.eve_sync_factor)
    self.shared_mem.write_1_meta('school', dbline.eve_school.id)
    self.shared_mem.write_1_meta('nr_of_cond_ed', 0)
    
    # Create dataqueue, detectorqueue and inqueue in the parent process,
    # since other processes (c_cam, c_detector) need to access them
    if dbline.cam_virtual_fps:
      self.dataqueue = c_buffer()
    else:
      self.dataqueue = c_buffer(block_put=False)
    self.detectorqueue = l_buffer('ONOOB')
    self.inqueue = s_queue()
    
    self.eve_worker = eve_worker(
      dbline, 
      my_worker.id,
      self.shared_mem.shm.name, 
      plugin_line.path,
      plugin_line.id,
      # Pass queues via args= to Process (do NOT store as self.xxx!):
      queues = (
        self.dataqueue,                    # 0: dataqueue
        self.detectorqueue,                # 1: detectorqueue
        self.inqueue,                      # 2: inqueue
        my_viewer.inqueue,                 # 3: viewer_queue
        my_worker.inqueue,                 # 4: worker_in
        my_worker.registerqueue,           # 5: worker_reg
        smtp_lock,                         # 6: smtp_lock (cross-process)
      ),
    ) 

  def build_string(self, i):
    # Build first half of the description (subject)
    if i['c_type'] == 1:
      result = 'Any movement detected'
    elif i['c_type'] in {2, 3}:
      result = str(i['x']) + ' predictions are '
    elif i['c_type'] in {4, 5}:
      result = 'Tag "' + self.tag_list[i['x']].name + '" is '
    elif i['c_type'] == 6:
      result = ('Tag "' + self.tag_list[i['x']].name + '" is in top '
        + str(round(i['y'])))
    else:
      result = ''   # safety fallback for unexpected c_type
    # Append comparison clause where applicable - c_type 1 and 6 are
    # already complete sentences and need no suffix
    if i['c_type'] in {2, 4}:
      result += 'above or equal ' + str(i['y'])
    elif i['c_type'] in {3, 5}:
      result += 'below or equal ' + str(i['y'])
    return(result) 
    
  def start(self):
    self.eve_worker.start()
    self.viewer.inqueue.display_qinfo(info = self.type + ' ' + str(self.id) +  ' Spawn: ')
    self.viewer.inqueue.start_data_loop()
  
  async def stop(self):
    if self.eve_worker.is_alive():
      await asyncio.to_thread(self.inqueue.put, ('stop',))
      try:
        await asyncio.to_thread(self.eve_worker.join, 5.0)
      except RuntimeError:
        pass  # executor already shutting down
      self.shared_mem.shm.close() 
      try:
        self.shared_mem.shm.unlink()
      except FileNotFoundError:
        pass
    
class eve_worker(mp_process):
  def __init__(self, 
      dbline, 
      worker_id,
      shm_name, 
      plugin_path,
      plugin_id,
      queues,
    ):
    # Pass queues via args= to Process - this is the mechanism that actually
    # works with spawn (queues get pickled at handover time, while
    # multiprocessing has its special reduction mode active):
    super().__init__(args=queues)
    self.type = 'E'
    self.id = dbline.id
    self.dbline = dbline
    # Only store pickleable data as instance attributes:
    self.tf_worker_id = worker_id
    self.cond_dict = {1:[], 2:[], 3:[], 4:[], 5:[]}
    self.last_saved_event_end = 0.0
    self.shm_name = shm_name
    self.event_name = None
    self.event_max_items = 32
    self.event_max_time = 120.0
    # Set by plugins: False puts every frame into the open event, no matter
    # where it is. A value > 0 closes an event once it holds that many frames
    self.event_match_area = True
    self.event_close_items = 0
    self.plugin_active = False
    self.plugin_path = plugin_path
    self.plugin_id = plugin_id

  def run(self):
    # self._args holds the queues we passed to __init__ as args=queues
    (dataqueue, detectorqueue, inqueue, viewer_queue, 
     worker_in, worker_reg, smtp_lock) = self._args
    asyncio.run(self.async_runner(
      dataqueue, detectorqueue, inqueue, viewer_queue, worker_in, worker_reg, smtp_lock, 
    )) 
    
  def sigint_handler(self, signal = None, frame = None ):
    self.got_sigint = True 

  async def in_queue_thread(self):
  # Needs to be cleaned up. Not everything is used anymore
    try:
      while self.do_run:
        received = await asyncio.to_thread(self.inqueue.get)
        #print(f'***** EVE Inqueue #{self.id}:', received) 
        if (received[0] == 'new_video'):
          async with self.vid_deque_lock:
            self.vid_deque.append(received[1:])
            while True:
              if (self.vid_deque 
                  and (self.last_saved_event_end - self.vid_deque[0][2]) > 240.0):
                listitem = self.vid_deque.popleft()
                try:
                  await aiofiles.os.remove(self.recordingspath + listitem[1])
                  await a_break_type(BR_SHORT)
                except FileNotFoundError:
                  self.logger.warning('c_eventers.py:new_video - Delete did not find: '
                    + self.recordingspath + listitem[1])# Liste der zu loeschenden Schluessel
                keys_to_delete = [item 
                  for item in self.vid_str_dict 
                  if item == str(listitem[0]) or item.endswith('_' + str(listitem[0]))]
                for key in keys_to_delete:
                    del self.vid_str_dict[key]
              else:
                await a_break_type(BR_SHORT)
                break
        elif (received[0] == 'purge_videos'):
          async with self.vid_deque_lock:
            for item in self.vid_deque.copy():
              try:
                await aiofiles.os.remove(self.recordingspath + item[1])
                await a_break_type(BR_SHORT)
              except FileNotFoundError:
                self.logger.warning('c_eventers.py:purge_videos - Delete did not find: '
                  + self.recordingspath + item[1])
            self.vid_deque.clear()
        elif (received[0] == 'set_alarm_email'):
          self.email_address = received[1]
        elif (received[0] == 'set_alarm_test'):
          # The alarm plugin reads it from the same dbline object
          self.dbline.eve_alarm_test = received[1]
        elif (received[0] == 'new_condition'):
          self.cond_dict[received[1]].append(received[2])
          await self.set_cam_counts()
        elif (received[0] == 'save_conditions'):
          self.cond_dict[received[1]] = json.loads(received[2])
          await self.set_cam_counts()
        elif (received[0] == 'set_event_params'):
          if (temp := received[1].get('event_name')) is not None:
            self.event_name = temp
          if (temp := received[1].get('event_max_items')) is not None:
            self.event_max_items = temp
          if (temp := received[1].get('event_max_time')) is not None:
            self.event_max_time = temp
          if (temp := received[1].get('plugin_active')) is not None:
            self.plugin_active = temp
          if (temp := received[1].get('event_time_gap')) is not None:
            self.shared_mem.write_1_meta('event_time_gap', temp)
          if (temp := received[1].get('event_match_area')) is not None:
            self.event_match_area = temp
          if (temp := received[1].get('event_close_items')) is not None:
            self.event_close_items = temp
        elif (received[0] == 'stop'):
          self.got_sigint = True
          self.do_run = False  
          if self.is_alive():
            if self._inq_task:
              self._inq_task.cancel()
              try:
                await self._inq_task
              except asyncio.CancelledError:
                pass
        else:
          self.logger.warning( 
              f'CA{self.id}: Unknown key in Inqueue: {received[0]}'
          )
    except Exception as fatal:
      self.logger.error('Error in process: ' 
        + self.logname 
        + ' - ' + self.type + str(self.id)
      )
      self.logger.critical("in_queue_thread crashed: %s", fatal, exc_info=True) 
    
  async def async_runner(self, dataqueue, detectorqueue, inqueue, 
      viewer_queue, worker_in, worker_reg, smtp_lock):
    try:
      # Set queues as instance attributes so the rest of the code
      # can access them via self.xxx as before:
      self.dataqueue = dataqueue
      self.detectorqueue = detectorqueue
      self.inqueue = inqueue
      self.viewer_queue = viewer_queue
      self.worker_in = worker_in
      self.worker_reg = worker_reg
      # Inject lock into c_event class so send_emails() can reach it
      # without threading it through every method call:
      c_event.smtp_lock = smtp_lock
      
      self.logname = 'eventer #'+str(self.id)
      self.logger = getLogger(self.logname)
      await alog_ini(self.logger, self.logname)
      setproctitle('CAM-AI-Eventer #' + str(self.id))
      self.dbline = await stream.objects.aget(id = self.id)
      self.shared_mem = shared_mem(
        source_dict = _SH_MEM_ITEMS, 
        shm_name=self.shm_name, 
      )
      self.tag_list_active = self.shared_mem.read_1_meta('school')
      self.tag_list = await asyncio.to_thread(get_taglist, self.tag_list_active)
      p = Path(self.plugin_path)
      plugin_mod = load_plugin(p)
      self.plugin = plugin_mod.plugin(self.dbline, self.tag_list, p, self.logger)
      self.logger.info(f'**** Eventer #{self.id} running Plugin: {self.plugin.name}')
      self.got_sigint = False
      self._inq_task = None
      self.sl = speedlimit(period = 0.0)
      self.som = speedometer()
      self.do_run = True
      loop = asyncio.get_running_loop()
      loop.add_signal_handler(signal.SIGINT, self.sigint_handler)
      self._inq_task = asyncio.create_task(
        self.in_queue_thread(), 
        name = 'in_queue_thread', 
      )
      self.display_ts = 0
      self.cond_dict = {1:[], 2:[], 3:[], 4:[], 5:[]}
      condition_lines = evt_condition.objects.filter(eventer_id=self.id)
      async for item in condition_lines:
        self.cond_dict[item.reaction].append(model_to_dict(item)) 
      datapath = await djconf.agetconfig('datapath', 'data/')
      self.recordingspath = await djconf.agetconfig(
        'recordingspath', 
        datapath + 'recordings/', 
      )
      os.environ["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
      if self.dbline.eve_gpu_nr_cv== -1:
        os.environ["CUDA_VISIBLE_DEVICES"] = ''
      else:  
        os.environ["CUDA_VISIBLE_DEVICES"] = str(self.dbline.eve_gpu_nr_cv)
      self.logger.info('**** Eventer #' + str(self.id)+' running GPU #' 
        + str(self.dbline.eve_gpu_nr_cv))
      self.event_dict = {}
      self.event_dict_lock = asyncio.Lock()
      self.vid_deque = deque()
      self.vid_deque_lock = asyncio.Lock()
      self.vid_str_dict = {}
      await self.set_cam_counts()
      self.display_deque = deque()
      self.tf_worker = tf_worker_client(self.worker_in, self.worker_reg, )
      self.tf_w_index = await self.tf_worker.register(self.tf_worker_id, prio = 2)
      await self.tf_worker.run_out(self.tf_w_index, self.logger, self.logname)
      self.motion_frame = [0,0,0.0]
      self.last_insert_ready = 0.0
      self.last_insert_start = float('inf')
      self.old_frame_ts = 0.0
      self.old_frame_time = 0.0
      self._tasks = []
      self.x_from_cam = -1
      self.y_from_cam = -1
      self._tasks.append(asyncio.create_task(self.check_events(), name="E:check_events"))
      self._tasks.append(asyncio.create_task(self.tags_refresh(), name="E:tags_refresh"))
      self._tasks.append(asyncio.create_task(self.inserter(), name="E:inserter"))
      if self.dbline.eve_webm_doit:
        self._tasks.append(asyncio.create_task(self.make_webm(), name="E:make_webm"))
      #self.inferencing_status = 0
      self.fps_limit_old = -1
      self.email_address = self.dbline.eve_alarm_email
      self.event_index_alt = 0
      self.virt_screw_status_old = 0
      #print(f'Launch: eventer #{self.id}')
      while not self.got_sigint:
        if streams_redis.check_if_counts_zero('E', self.id):
          await a_break_type(BR_LONG)
          continue
        frameline = await self.dataqueue.get(timeout = 2.0)
        if frameline is None:
          continue
        if not self.do_run:
          break  
        if (frameline[0] is not None 
            and self.sl.greenlight(frameline[2])):
          if frameline[1].shape[:2] != (self.y_from_cam, self.x_from_cam):
            self.y_from_cam, self.x_from_cam = frameline[1].shape[:2]
            self.shared_mem.write_1_meta('aoi_xdim', self.x_from_cam)
            self.shared_mem.write_1_meta('aoi_ydim', self.y_from_cam)
            self.linewidth = 4
            self.textheight = 1
            self.textthickness = 2
          await self.run_one(frameline)  
        else:
          await a_break_type(BR_MEDIUM)
      await self.dataqueue.stop()
      self.logger.info('Finished Process '+self.logname+'...')
      await self.tf_worker.stop_out(self.tf_w_index)
      await self.tf_worker.unregister(self.tf_w_index)
      if hasattr(self, "_tasks"):
        for t in self._tasks:
          t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
      if getattr(self, "_inq_task", None):
        self._inq_task.cancel()
        try:
          await self._inq_task
        except asyncio.CancelledError:
          pass
    except Exception as fatal:
      self.logger.error(
        'Error in process: ' 
        + self.logname 
        + ' - ' + self.type + str(self.id)
      )
      self.logger.critical("async_runner crashed: %s", fatal, exc_info=True)
      self.logger.info('Restarting process...')
      while True:
        await a_break_type(BR_LONG)
        if not startup_redis.get_start_stream_busy(): 
          break
      startup_redis.set_start_stream_busy(self.id)
      os.kill(os.getpid(), SIGKILL)
    except Exception as fatal:
      self.logger.error(
        'Error in process: ' 
        + self.logname 
        + ' - ' + self.type + str(self.id)
      )
      self.logger.critical("async_runner crashed: %s", fatal, exc_info=True)

  async def run_one(self, frame):
    if streams_redis.view_from_dev('E', self.id):
      if self.fps_limit_old != (new_fps := self.shared_mem.read_1_meta('fps_limit')):
        if new_fps == 0:
          self.sl.period = 0.0
        else:
          self.sl.period = 1.0 / new_fps
        self.fps_limit_old = new_fps
      if self.do_run and frame[0]:
        await self.display_events(frame)
        await a_break_type(BR_SHORT)
    else:    
      await a_break_type(BR_LONG)
    if self.do_run and self.dbline.eve_view:
      fps = self.som.gettime()
      if fps:
        self.dbline.eve_fpsactual = fps
        streams_redis.fps_to_dev('E', self.id, fps)

  async def set_cam_counts(self):
    if any([len(self.cond_dict[x]) for x in range(2,6)]):
      add_data_count(self.type, self.id) #just switch 0 or 1
    else:
      take_data_count(self.type, self.id)
    if self.cond_dict[3]:
      add_record_count(self.type, self.id)
    else:
      take_record_count(self.type, self.id)
    await a_break_type(BR_SHORT)
    
  def check_out_due(self, item):
    # The gap is measured from the moment the last frame arrived here, not
    # from its capture time. Otherwise a processing delay above
    # event_time_gap closes every event before its next frame arrives
    return(time() - item.last_add_ts > self.shared_mem.read_1_meta('event_time_gap')
      or item.end > item.start + self.event_max_time
      or item.name != self.event_name)

  async def check_event(self, i, item):
    await a_break_type(BR_SHORT)
    if self.dbline.cam_virtual_fps:
      newtime = streams_redis.get_virt_time(self.id)
    else:
      newtime = time() 
    if item.end < newtime - 2 * self.event_max_time:
      async with self.event_dict_lock:
        self.event_dict.pop(i, None)
      return()
    if self.check_out_due(item):
      item.check_out_ts = item.end
    if item.check_out_ts is None:
      return()
    predictions = await item.pred_read(max=1.0)
    item.do_alarm = await resolve_rules(self.cond_dict[5], predictions) 
    item.goes_to_school = await resolve_rules(self.cond_dict[2], predictions)
    if self.cond_dict[3]: #Video
      predictions = await item.pred_read(max=1.0)
    if getattr(item, "video_failed", False):
      item.isrecording = False
    else:
      item.isrecording = await resolve_rules(self.cond_dict[3], predictions)
    if await resolve_rules(self.cond_dict[4], predictions):
      item.to_email = self.email_address
    else:
      item.to_email = ''
    is_done = True
    if item.goes_to_school or item.isrecording or item.to_email or item.do_alarm:
      if not await afree_quota(item.stream_creator):
        self.logger.warning(f'EV{self.id}: Did not save the event because of low quota')
        async with self.event_dict_lock:
          self.event_dict.pop(i, None)
        return()
      if item.isrecording:
        async with self.vid_deque_lock:
          if (checkbool := (self.vid_deque 
              and item.check_out_ts <= self.vid_deque[-1][2])):
            my_vid_list = [v_item for v_item in self.vid_deque 
              if (item.start <= v_item[2] +self.dbline.cam_ffmpeg_segment + 10.0  
                and item.end >= v_item[2] - 10.0)] 
            try:
              my_vid_start = my_vid_list[0][2]
            except IndexError:
              self.logger.warning(f"No matching videos for event {i}: (start={item.start},  "
                f"end={item.end}, deque={[v[2] for v in self.vid_deque]})")
              item.video_failed = True
              return()
        if checkbool:
          vid_offset = item.focus_time - my_vid_start
          vid_offset = max(vid_offset, 0.0)
          my_vid_str = '_'.join([str(sublist[0]) for sublist in my_vid_list])
          if my_vid_str in self.vid_str_dict:
            item.savename=self.vid_str_dict[my_vid_str]
            isdouble = True
          else:
            await item.dbline.asave()
            item.savename = ('E_'
              +str(item.dbline.id).zfill(12)+'.mp4')
            savepath = (self.recordingspath + item.savename)
            temppath = (self.recordingspath + 'temp_' + item.savename)
            if len(my_vid_list) == 1: 
              await aioshutil.copyfile(
                self.recordingspath + my_vid_list[0][1], 
                savepath
              )
            else:
              listfilename = (self.recordingspath + 'T_'
                + str(item.dbline.id).zfill(12)+'.temp')
              listfilename = await aiofiles.os.path.abspath(listfilename)
              await a_break_type(BR_SHORT)
              savepath = await aiofiles.os.path.abspath(savepath)
              await a_break_type(BR_SHORT)
              async with aiofiles.open(listfilename, 'w') as f1:
                for line in my_vid_list:
                  await f1.write(
                    'file ' 
                    + await aiofiles.os.path.abspath(self.recordingspath + line[1]) 
                    + '\n'
                  )
              await a_break_type(BR_SHORT)
              cmd = [
                  'ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
                  '-f', 'concat', '-safe', '0', '-i', listfilename,
                  '-c', 'copy', temppath,
              ]
              proc = await asyncio.create_subprocess_exec(
                  *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
              )
              _, stderr = await proc.communicate()
              try:
                await aiofiles.os.remove(listfilename)
              except FileNotFoundError:
                pass
              if proc.returncode != 0 or not await aiofiles.os.path.exists(temppath):
                self.logger.error(
                  f"ffmpeg concat failed rc={proc.returncode}, out='{temppath}' fehlt. "
                  f"stderr: {stderr.decode(errors='ignore').strip()}"
                )
                async with self.event_dict_lock:
                  self.event_dict.pop(i, None)
                return()
              try:
                await asyncio.to_thread(os.replace, temppath, savepath)
              except OSError:
                await aioshutil.move(temppath, savepath)
            if self.dbline.eve_webm_doit:
              eventers_redis.push_to_webm(self.id, savepath)
            self.vid_str_dict[my_vid_str] = item.savename
            isdouble = False
          item.dbline.videoclip = item.savename[:-4]
          item.dbline.double = isdouble
          await item.dbline.asave()
          if not isdouble:
            proc = await asyncio.create_subprocess_exec(
              'ffmpeg', 
              '-ss', str(vid_offset), 
              '-v', 'fatal', 
              '-i', savepath, 
              '-vframes', '1', 
              '-q:v', '2', 
              savepath[:-4]+'.jpg'
            )
            await proc.wait()
        else:  
          is_done = False
      if is_done:
        if self.plugin_active:
          temp = None  
        else:
          temp = self.cond_dict
        await item.save(cond_dict = temp)
        if item.do_alarm:
          await self.plugin.action(predictions, item)
    if is_done: 
      self.last_saved_event_end = item.check_out_ts
      async with self.event_dict_lock:
        self.event_dict.pop(i, None)

  async def check_events(self):
    try:
      while self.do_run:
        if is_raspi():
          await(a_break_type(BR_LONG))
        else:  
          await(a_break_type(BR_MEDIUM))
        async with self.event_dict_lock:
          check_list = list(self.event_dict.items())
        for i, item in check_list:
          await(a_break_type(BR_SHORT))
          await self.check_event(i, item)
    except Exception as fatal:
      self.logger.error('Error in process: ' 
        + self.logname 
        + ' - ' + self.type + str(self.id)
      )
      self.logger.critical("check_events crashed: %s", fatal, exc_info=True)
      self.logger.info('Restarting process...')
      while startup_redis.get_start_stream_busy(): 
        await a_break_type(BR_LONG)
      startup_redis.set_start_stream_busy(self.id)
      os.kill(os.getpid(), SIGKILL)

  async def tags_refresh(self):
    try:
      while self.do_run:
        await(a_break_time(60.0))
        if self.tag_list_active != self.shared_mem.read_1_meta('school'):
          self.tag_list_active = self.shared_mem.read_1_meta('school')
          self.taglist = await database_sync_to_async(get_taglist)(self.tag_list_active)
    except Exception as fatal:
      self.logger.error('Error in process: ' 
        + self.logname 
        + ' - ' + self.type + str(self.id)
      )
      self.logger.critical("tags_refresh crashed: %s", fatal, exc_info=True)
      
  async def inserter(self):
    try:
      while (not (await self.tf_worker.check_ready(self.tf_w_index))):
        await a_break_type(BR_LONG)
      detector_buffer = deque()
      while self.do_run:
        while True:
          frame = await self.detectorqueue.get()
          if frame == 'stop':
            break
          else:
            self.last_insert_start = frame[2]
            detector_buffer.append(frame)
            await a_break_type(BR_SHORT)  
        if detector_buffer:
          imglist = [
            await asyncio.to_thread(
              cv.cvtColor, 
              frame[1], 
              cv.COLOR_BGR2RGB, 
            ) for frame in detector_buffer
          ]
          del frame
          await self.tf_worker.ask_pred(
            self.shared_mem.read_1_meta('school'), 
            imglist, 
            self.tf_w_index,
          )
          predictions = []
          for frame in detector_buffer:
            if len(predictions) == 0:
              predictions = await self.tf_worker.get_from_outqueue(self.tf_w_index)
            prediction = predictions[0]
            predictions = predictions[1:]
            frame = frame + [prediction] 
            found = None
            margin = self.shared_mem.read_1_meta('margin')
            async with self.event_dict_lock:
              # Checked out events stay in the dict until save() is done
              # and they get popped - they must not shadow open ones
              check_list = [
                item for item in self.event_dict.values()
                if item.check_out_ts is None
              ]
            for item in check_list:
              if not self.event_match_area:
                found = item
                break
              # Match against last_box, the rectangle of the event's most
              # recent frame. self[0..3] lags behind by design and would
              # collect frames from all over the scene
              if hasoverlap((frame[3][0] - margin, frame[3][1] + margin,
                  frame[3][2] - margin, frame[3][3] + margin),
                  item.last_box):
                found = item
                break
              await a_break_type(BR_SHORT) 
            if found is None:
              async with self.event_dict_lock:
                event_index = round(time() * 1000)
                while event_index <= self.event_index_alt:
                  event_index += 1
                self.event_index_alt = event_index  
                new_event = await c_event.create(
                  tf_worker = self.tf_worker, 
                  tf_w_index = self.tf_w_index, 
                  frame = frame, 
                  margin = margin, 
                  eventer_dbl = self.dbline, 
                  school_nr = self.shared_mem.read_1_meta('school'), 
                  idx = event_index, 
                  shrink_factor = self.shared_mem.read_1_meta('shrink_factor'), 
                  logger = self.logger, 
                  max_items = self.event_max_items,
                  name = self.event_name,
                )
                self.event_dict[event_index] = new_event
                await self.merge_events()
            else: 
              async with self.event_dict_lock:
                if found.check_out_ts is None:  # may have changed while awaiting
                  found.add_frame(frame)
                  await self.merge_events()
          self.last_insert_ready = frame[2]
          #self.inferencing_status = 2
          del frame
          detector_buffer.clear()
        else:
          await a_break_type(BR_SHORT)  
      return()  
    except Exception as fatal:
      self.logger.error('Error in process: ' 
        + self.logname 
        + ' - ' + self.type + str(self.id)
      )
      self.logger.critical("inserter crashed: %s", fatal, exc_info=True)
      self.logger.info('Restarting process...')
      while startup_redis.get_start_stream_busy(): 
        await a_break_type(BR_LONG)
      startup_redis.set_start_stream_busy(self.id)
      os.kill(os.getpid(), SIGKILL)

  async def display_events(self, frame):
    if len(self.display_deque) >= 10: 
      self.display_deque.popleft()  
      await a_break_type(BR_SHORT)
      return()   
    self.display_deque.append(frame)
    async with self.event_dict_lock:
      display_list = [
        item for item in self.event_dict.values() if item.check_out_ts is None
      ]
    new_frame_time = self.display_deque[0][2]
    leave = ((new_frame_ts := time()) - self.old_frame_ts 
      < (new_frame_time - self.old_frame_time) * 0.75)
    self.old_frame_ts = new_frame_ts
    self.old_frame_time = new_frame_time
    if leave:
      await a_break_type(BR_SHORT)
      return()
    if (display_list 
        and (new_frame_time 
          <= self.last_insert_start + self.shared_mem.read_1_meta('sync_factor'))
        and (new_frame_time 
          > self.last_insert_ready + self.shared_mem.read_1_meta('sync_factor'))):
      await a_break_type(BR_SHORT)
      return()
    newframe = self.display_deque.popleft()
    newframe[1] = newframe[1].copy()  # Ensure the array is writable    
    sync_factor = self.shared_mem.read_1_meta('sync_factor')
    # Boxes stay visible only shortly after their last detection. The event
    # itself stays open for event_time_gap to bridge detection dropouts
    hold_time = 1.0
    for item in display_list:
      # Skip frames from before the event began or long after its last frame
      if not (item.start + sync_factor
          <= new_frame_time
          <= item.end + sync_factor + hold_time):
        continue
      predictions = await item.pred_read(max=1.0)
      if await resolve_rules(self.cond_dict[1], predictions):
        if self.shared_mem.read_1_meta('nr_of_cond_ed') <= 0:
          self.shared_mem.write_1_meta('last_cond_ed', 1)
        if await resolve_rules(
            self.cond_dict[self.shared_mem.read_1_meta('last_cond_ed')], 
            predictions, 
          ):
          colorcode= (0, 0, 255)
        else:
          colorcode= (0, 255, 0)
        tag_display_list = [(j, predictions[j]) for j in range(1, len(self.tag_list)) 
          if predictions[j] >= 0.5]
        tag_display_list.sort(key = lambda x: -x[1])
        tag_display_list = tag_display_list[:3]
        await asyncio.to_thread(
          cv.rectangle, 
          newframe[1], 
          (item[0], item[2]),
          (item[1], item[3]),
          colorcode, 
          self.linewidth, 
        ) 
        if item[2] < (self.dbline.cam_yres - item[3]):
          y0 = item[3] + 30 * self.textheight
        else:
          y0 = item[2] - (10 + (len(tag_display_list) - 1) * 30) * self.textheight
        if y0 > frame[1].shape[0] - 5 or y0 < 5:
          y0 = item[2] + 30 * self.textheight
        for j in range(len(tag_display_list)):
          await asyncio.to_thread(
            cv.putText, 
            newframe[1], 
            self.tag_list[tag_display_list[j][0]].name[:3]
            +' - '+str(round(tag_display_list[j][1],2)), 
            (item[0] + 5, round(y0 + j * 30 * self.textheight)), 
            cv.FONT_HERSHEY_SIMPLEX, 
            self.textheight, 
            colorcode, 
            self.textthickness, 
            cv.LINE_AA, 
          ) 
    if newframe[1].shape[1] > (new_xdim := self.shared_mem.read_1_meta('x_canvas')):
      newframe[1] = c_convert(newframe[1], typein=1, xout=new_xdim) 
    await self.viewer_queue.put(newframe)
    del newframe  
    
  async def merge_events(self):
    # Caller must hold event_dict_lock - both call sites in inserter() do.
    # Never take it here: asyncio.Lock is not reentrant, the first real
    # merge would deadlock the eventer
    time_gap = self.shared_mem.read_1_meta('event_time_gap')
    while True:
      del_set = set()
      i_list = list(self.event_dict.items())
      for i, event_i in i_list:
        # An event already merged away must neither swallow others nor
        # be swallowed twice - both silently destroy or duplicate frames
        if i in del_set or event_i.check_out_ts:
          continue
        for j, event_j in i_list:
          if j <= i or j in del_set or event_j.check_out_ts:
            continue
          if abs(event_i.end - event_j.end) > time_gap:
            continue
          # last_box is the rectangle of the most recent frame. self[0..3]
          # lags behind by design and would merge events that are far
          # apart in space
          if (self.event_match_area
              and not hasoverlap(event_i.last_box, event_j.last_box)):
            continue
          event_i[0] = min(event_i[0], event_j[0])
          event_i[1] = max(event_i[1], event_j[1])
          event_i[2] = min(event_i[2], event_j[2])
          event_i[3] = max(event_i[3], event_j[3])
          event_i.start = min(event_i.start, event_j.start)
          event_i.end = max(event_i.end, event_j.end)
          event_i.merge_frames(event_j)
          del_set.add(j)
        await a_break_type(BR_SHORT)
      if not del_set:
        break
      for j in del_set:
        self.event_dict.pop(j, None)
    if self.event_close_items:
      for item in self.event_dict.values():
        if (item.check_out_ts is None
            and len(item.frames) >= self.event_close_items):
          # check_event() saves it, the inserter opens a new one
          item.check_out_ts = item.end

  async def make_webm(self):
    try:
      while self.do_run:
        if (mp4_file := eventers_redis.pop_from_webm(self.id)):
          mp4_file = self.recordingspath + mp4_file.decode()
          webm_file = mp4_file[:-4] + '.webm'
          if self.dbline.eve_webm_procnum_limit:
            descriptor = ['taskset', '-c', '0', ]
          else:
            descriptor = [] 
          descriptor += ['ffmpeg', ]
          descriptor += ['-v', 'fatal', ]
          if self.dbline.eve_webm_fps:
            descriptor += ['-r', str(self.dbline.eve_webm_fps), ]
          if self.dbline.eve_webm_threads:
            descriptor += ['-threads', str(self.dbline.eve_webm_threads), ]
          descriptor += ['-i', mp4_file, ]
          if self.dbline.eve_webm_crf:
            descriptor += ['-crf', str(self.dbline.eve_webm_crf), ]
          if self.dbline.eve_webm_width:
            descriptor += ['-vf', 'scale=' + str(self.dbline.eve_webm_width)+':-1', ]
          descriptor += [webm_file, ]
          await a_break_type(BR_SHORT)
          process = await asyncio.create_subprocess_exec(*descriptor)
          await process.wait()
        await a_break_time(10.0)
    except Exception as fatal:
      self.logger.error('Error in process: ' 
        + self.logname 
        + ' - ' + self.type + str(self.id)
      )
      self.logger.critical("makewebm crashed: %s", fatal, exc_info=True)
