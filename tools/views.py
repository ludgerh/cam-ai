# tools/views.py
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

import json
import os
import subprocess
import shutil
import cv2 as cv
from asgiref.sync import async_to_sync
from requests import get as rget
from requests.exceptions import RequestException
from pathlib import Path
from zipfile import ZipFile
from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.contrib.auth import logout
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.decorators import login_required
from django.db.models.functions import Lower
from django.views.generic.base import TemplateView
from django.shortcuts import render, redirect
from django.http import HttpResponse, FileResponse
from django.forms.models import model_to_dict
from globals.c_globals import viewables, trainers, tf_workers
from core.models import plugin
from camai.c_settings import safe_import
from camai.passwords import db_password
from camai.version import version
from tools.l_tools import djconf
from tools.l_break import break_type, BR_LONG
from startup.redis import my_redis as startup_redis
from streams.models import stream
from eventers.models import evt_condition
from users.models import userinfo
from access.c_access import access
from eventers.event_counts import add_event_counts
from schools.image_counts import add_image_counts
from access.models import access_control
from tf_workers.models import school, worker
from trainers.models import trainer, trainframe, trainframe_imex
from .models import camurl

#from .forms import UploadFileForm
#from pprint import pprint

db_database = safe_import('db_database')
no_nginx = safe_import('localaccess')

BASE_PATH = Path(settings.BASE_DIR)
DATAPATH = djconf.getconfigpath('datapath', default = 'data/', base = BASE_PATH)
SCHOOLSPATH = djconf.getconfigpath('schools_dir', default = 'schools/', base = DATAPATH)
VIRT_CAM_PATH = djconf.getconfigpath(
  'virt_cam_path', 
  default = 'virt_cam_path/', 
  base = DATAPATH,
) 
VIRT_CAM_PATH.mkdir(parents=True, exist_ok=True)
PARENTPATH = BASE_PATH.parent
(PARENTPATH / 'temp').mkdir(parents=True, exist_ok=True)
DOWN_BACKUP_PATH = PARENTPATH / 'temp' / 'backup'
shutil.rmtree(DOWN_BACKUP_PATH, ignore_errors=True)

class myTemplateView(LoginRequiredMixin, TemplateView):

  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    context.update({
      'version' : djconf.getconfig('version', 'X.Y.Z'),
      'is_public' : djconf.getconfigbool('is_public_server', False),
      'debug' : settings.DEBUG,
      'tf_debug' : self.request.user.is_superuser and djconf.getconfigbool(
        'do_tf_debug', 
        True,
      ),
      'camlist' : add_event_counts(access.filter_items(
        stream.objects.filter(active=True).filter(cam_mode_flag__gt=0), 'C', 
        self.request.user, 'R'
      )),
      'detectorlist' : access.filter_items(
        stream.objects.filter(active=True).filter(det_mode_flag__gt=0), 'D', 
        self.request.user, 'R'
      ),
      'eventerlist' : access.filter_items(
        stream.objects.filter(active=True).filter(eve_mode_flag__gt=0), 'E', 
        self.request.user, 'R'
      ),
      'schoollist' : add_image_counts(access.filter_items(
        school.objects.filter(active=True), 'S', 
        self.request.user, 'R'
      )),
      'schoollist_write' : access.filter_items(
        school.objects.filter(active=True), 'S', 
        self.request.user, 'W'
      ),
    })
    return context
      
class cam_inst_view(myTemplateView):   

  def get_context_data(self, **kwargs):
    streamlimit = userinfo.objects.get(user = self.request.user.id).allowed_streams
    streamcount = stream.objects.filter(creator = self.request.user.id, active = True, ).count()
    context = super().get_context_data(**kwargs)
    context.update({
      'streamlimit' : streamlimit,
      'streamcount' : streamcount,
      'mayadd' : (streamlimit > streamcount),
    })
    return context

class inst_cam_easy(cam_inst_view):
  template_name = 'tools/inst_cam_easy.html'

class inst_cam_expert(cam_inst_view):
  template_name = 'tools/inst_cam_expert.html' 

  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    context.update({
      'camurls' : camurl.objects.all().order_by(Lower('type')),
      'ipaddress' : kwargs['ip'],
      'ports' : json.loads(kwargs['ports']),
    })
    return context 
    
class inst_virt_cam(cam_inst_view):
  template_name = 'tools/inst_virt_cam.html'  
  
  def post(self, request):
    uploaded_file = request.FILES['file']
    fs = FileSystemStorage(location='temp/upload')
    filename = fs.save(uploaded_file.name, uploaded_file)
    file_path = fs.path(filename)
    cmds = ['ffprobe', '-v', 'fatal']
    cmds += ['-print_format', 'json', '-show_streams', file_path]
    p = subprocess.Popen(cmds, stdout = subprocess.PIPE)
    output, _ = p.communicate()
    probe = json.loads(output)
    #pprint(probe)
    if len(probe):
      duration = 0.0
      for item in probe['streams']:
        duration = max(duration, float(item['duration']))
      if duration < 1.0:
        print('Too short', duration)
        return redirect('/tools/virt_cam_error/too_short/'+str(round(duration * 1000))+'/')
      else:   
        print('OK', duration)
    else:
      print('This is not a Video File.')
      return redirect('/tools/virt_cam_error/no_video/0/')
    newstream = stream()
    newstream.save()
    filename = 'virt_cam_' + str(newstream.id) + '.' + filename.split('.')[-1]
    shutil.move(file_path, VIRT_CAM_PATH / filename)
    newstream.cam_url = filename
    newstream.eve_school = school.objects.filter(active=True).first()
    newstream.creator = request.user
    newstream.det_plugin = plugin.objects.get(type = 'D', default = True)
    newstream.eve_alarm_plugin = plugin.objects.get(type = 'A', default = True)
    newstream.encrypted = djconf.getconfigbool('is_public_server', False)
    cap = cv.VideoCapture(VIRT_CAM_PATH / filename)
    try:
      newstream.cam_xres = int(cap.get(cv.CAP_PROP_FRAME_WIDTH))
      newstream.cam_yres = int(cap.get(cv.CAP_PROP_FRAME_HEIGHT))
      newstream.cam_virtual_fps = cap.get(cv.CAP_PROP_FPS)
      newstream.name = 'Virtual Camera ' + str(round(newstream.cam_virtual_fps, 2)) + 'fps'
      newstream.save(update_fields=(
        'name',
        'cam_url', 
        'eve_school', 
        'creator', 
        'cam_xres', 
        'cam_yres', 
        'cam_virtual_fps', 
        'det_plugin', 
        'eve_alarm_plugin', 
        'encrypted', 
      ))
    finally:
      cap.release()
    if not request.user.is_superuser:
      myaccess = access_control()
      myaccess.vtype = 'X'
      myaccess.vid = newstream.id
      myaccess.u_g_nr = request.user.id
      myaccess.r_w = 'W'
      myaccess.save()
      access.read_list_async()
    while startup_redis.get_start_stream_busy():
      break_type(BR_LONG)
    startup_redis.set_start_stream_busy(newstream.id)
    while (not (newstream.id in viewables and 'stream' in viewables[newstream.id])):
      break_type(BR_LONG)
    evt_condition.objects.filter(eventer = newstream).delete()
    new_condition = evt_condition(reaction = 1, eventer = newstream, y = 1)
    my_eventer = viewables[newstream.id]['E']
    my_eventer.inqueue.put(('new_condition', 1, model_to_dict(new_condition)))
    new_condition.save()
    return redirect('/')
    
class virt_cam_error(cam_inst_view):
  template_name = 'tools/virt_cam_error.html'  

  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    context.update({
      'text' : kwargs['text'],
      'length' : kwargs['length'] / 1000.0,
    })
    return context 

class scan_cam_expert(cam_inst_view):
  template_name = 'tools/scan_cam_expert.html'

class addschool(myTemplateView):
  template_name = 'tools/addschool.html'

  def get_context_data(self, **kwargs):
    schoollimit = userinfo.objects.get(user = self.request.user.id).allowed_schools
    schoolcount = school.objects.filter(creator = self.request.user.id, active = True, ).count()
    context = super().get_context_data(**kwargs)
    context.update({
      'schoollimit' : schoollimit,
      'schoolcount' : schoolcount,
      'mayadd'      : schoollimit > schoolcount,
      'is_linked'   : len(trainer.objects.get(id=1).wsname) > 0,
    })
    return context

class linkservers(myTemplateView):
  template_name = 'tools/linkservers.html'

  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    context.update({
      'workerlist' : worker.objects.filter(active=True),
      'trainerlist' : trainer.objects.filter(active=True),
    })
    return context

class reboot(myTemplateView):
  template_name = 'tools/reboot.html'

class shutdown(myTemplateView):
  template_name = 'tools/shutdown.html'
      
class upgrade(myTemplateView):
  template_name = 'tools/upgrade.html'

  def get_context_data(self, **kwargs):
    # Servers without internet access can upgrade from a ZIP file in
    # temp/upgrade, so a failing GitHub request must not break the page.
    new_version = None
    zip_url = ''
    url = 'https://api.github.com/repos/ludgerh/cam-ai/releases/latest'
    try:
      response = rget(url, timeout = 10)
      if response.status_code == 200:
        response = json.loads(response.text)
        new_version = response['tag_name'][1:]
        zip_url = response['zipball_url']
    except RequestException:
      pass
    upgrade_dir = PARENTPATH / 'temp' / 'upgrade'
    local_zips = sorted(
      upgrade_dir.glob('*.zip'),
      key = lambda x: x.stat().st_mtime,
    )
    context = super().get_context_data(**kwargs)
    context.update({
      'new_version' : new_version,
      'zip_url' : zip_url,
      'local_zip' : local_zips[-1].name if local_zips else None,
      'upgrade_dir' : str(upgrade_dir),
    })
    return context
      
class backup(myTemplateView):
  template_name = 'tools/backup.html'
    
def downbackup(request, school_nr = None):
  if not request.user.is_superuser:
    return HttpResponse('No Access.', status=403)
  if school_nr:
    down_file_name = f'CAM-AI-school-{school_nr}.zip'
  else:  
    down_file_name = f'CAM-AI-backup-{version}.zip'
  if no_nginx:
    response = FileResponse(
      open(DOWN_BACKUP_PATH / down_file_name, 'rb'), 
      as_attachment = True, 
      filename = down_file_name,
    )
  else:     
    response = HttpResponse()
    response['Content-Disposition'] = 'attachment; filename=' + down_file_name
    response['X-Accel-Redirect'] = '/protected/backup/' + down_file_name
  return(response)

      
class restore(myTemplateView):
  template_name = 'tools/restore.html'
    
  def dispatch(self, request, *args, **kwargs):
    if not request.user.is_superuser:
      return HttpResponse('No Access.', status=403)
    return super().dispatch(request, *args, **kwargs)
    
  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    context.update({
      'phase' : 0,
    })
    return context
    
def merge_frames_dir(source_dir, target_dir):
  # Move every file from source_dir into target_dir without touching what is
  # already there. Missing subdirectories are created on the fly. Returns
  # {old_relative_name : new_relative_name} for every file that had to be
  # renamed because a file of that name existed already.
  renamed = {}
  target_dir.mkdir(parents = True, exist_ok = True)
  for source_path in sorted(source_dir.rglob('*')):
    if not source_path.is_file():
      continue
    rel_path = source_path.relative_to(source_dir)
    target_path = target_dir / rel_path
    target_path.parent.mkdir(parents = True, exist_ok = True)
    if target_path.exists():
      stem = rel_path.stem
      suffix = rel_path.suffix
      counter = 1
      while target_path.exists():
        target_path = target_path.with_name(f'{stem}_{counter}{suffix}')
        counter += 1
      renamed[rel_path.as_posix()] = (
        target_path.relative_to(target_dir).as_posix())
    shutil.move(str(source_path), str(target_path))
  shutil.rmtree(source_dir, ignore_errors = True)
  return(renamed)

def merge_coded_dir(source_dir, target_dir, renamed):
  # Same as merge_frames_dir(), but the layout is <resolution>/<bucket>/
  # <file>.cod. The rename map of the frames is applied here as well, so that
  # image and coded file keep the same base name.
  target_dir.mkdir(parents = True, exist_ok = True)
  for source_path in sorted(source_dir.rglob('*')):
    if not source_path.is_file():
      continue
    rel_path = source_path.relative_to(source_dir)
    if renamed and len(rel_path.parts) > 1:
      frames_key = Path(*rel_path.parts[1:]).with_suffix('.bmp').as_posix()
      if frames_key in renamed:
        rel_path = (Path(rel_path.parts[0])
          / Path(renamed[frames_key]).with_suffix('.cod'))
    target_path = target_dir / rel_path
    target_path.parent.mkdir(parents = True, exist_ok = True)
    shutil.move(str(source_path), str(target_path))
  shutil.rmtree(source_dir, ignore_errors = True)

def patch_db_dat(data_file, renamed):
  # Rewrite the name column of the export file for all frames that were
  # renamed while merging, so that the DB rows still point to real files.
  name_index = trainframe_imex.index('name')
  patched_file = data_file.with_name(data_file.name + '.patched')
  with data_file.open('r', encoding = 'utf-8') as f_in:
    with patched_file.open('w', encoding = 'utf-8') as f_out:
      for line in f_in:
        fields = line.rstrip('\n').split('\t')
        if len(fields) > name_index and fields[name_index] in renamed:
          fields[name_index] = renamed[fields[name_index]]
        f_out.write('\t'.join(fields) + '\n')
  patched_file.replace(data_file)
    
class process_restore(myTemplateView):  
  template_name = 'tools/process_restore.html'  
    
  def dispatch(self, request, *args, **kwargs):
    self.post_dict = request.POST.dict()
    self.job_type = self.post_dict['job_type']
    if not (request.user.is_superuser or self.job_type == 'import'):
      return HttpResponse('No Access.', status=403)
    return super().dispatch(request, *args, **kwargs)
    
  def post(self, request, *args, **kwargs):
    context = self.get_context_data()
    #print(self.post_dict)
    if self.post_dict['status'] != 'OK':
      context.update({
        'code' : 5,
        'message' : 'Remote server said: ' + self.post_dict['status'],
      })
      return self.render_to_response(context)
    if self.job_type == 'restore':
      check_files = ('check_files' in self.post_dict 
        and self.post_dict['check_files'] == 'on')
      check_db = ('check_db' in self.post_dict 
        and self.post_dict['check_db'] == 'on')
    elif self.job_type == 'import':
      check_models = ('check_models' in self.post_dict 
        and self.post_dict['check_models'] == 'on')
      check_frames = ('check_frames' in self.post_dict 
        and self.post_dict['check_frames'] == 'on')
    safe_name = Path(self.post_dict['file_name']).name
    zip_file = DOWN_BACKUP_PATH / safe_name
    if not zip_file.exists():
      context.update({
        'code' : 1,
        'message' : 'Zip-File missing...',
      })
      return self.render_to_response(context)
    if self.job_type == 'restore':
      unpack_dir = settings.BASE_DIR / 'temp' / 'unpack' / 'data'
    else:
      # Unpack on the file system of the schools, so that moving frames and
      # coded files into the school below is a rename. Across file systems
      # shutil.move() copies everything, which takes many minutes for big
      # schools. A restart during that copy left a school without DB rows.
      unpack_dir = SCHOOLSPATH / '.unpack'
    shutil.rmtree(unpack_dir, ignore_errors=True)
    unpack_dir.mkdir(parents=True, exist_ok=True)
    with ZipFile(zip_file) as zf:
      zf.extractall(unpack_dir)
    zip_file.unlink(missing_ok=True) 
    version_file = unpack_dir / 'upload.cfg' 
    if self.job_type == 'import':
      # Take the item with the highest id (= the most recently created one):
      school_line = school.objects.filter(name = 'temp123school456name789magic').latest('id')
    try:
      file_meta = {}
      with version_file.open(encoding='utf-8', errors='ignore') as f:
        for line in f:
          line = line.strip()
          if not line or line.startswith('#'):
            continue
          if '=' in line:
            key, value = line.split('=', 1)
            value = value.strip()
            if len(value) >= 2 and value.startswith("'") and value.endswith("'"):
              value = value[1:-1]
            file_meta[key.strip()] = value
    except FileNotFoundError:   
      context.update({
        'code' : 2,
        'message' : 'Version-File missing...',
      })
      if self.job_type == 'import':
        school_line.delete()
      return self.render_to_response(context)
    if 'version' not in file_meta:   
      context.update({
        'code' : 3,
        'message' : 'Version-File not correct...',
      })
      if self.job_type == 'import':
        school_line.delete()
      return self.render_to_response(context)
    if (not djconf.getconfigbool('import_ignore_version', default = False) 
      and file_meta['version'] != version):   
      context.update({
        'code' : 4,
        'message' : 'Version mismatch: (' + file_meta['version'] + ' <> ' + version +')'
      })
      if self.job_type == 'import':
        school_line.delete()
      return self.render_to_response(context)
    if self.job_type == 'restore':
      for item in viewables.values():
        async_to_sync(item['stream'].stop)()
      if check_db:
        cmd = ['mariadb', '--user=CAM-AI', '--host=localhost', db_database]
        env = dict(os.environ, MYSQL_PWD = db_password)
        with open(unpack_dir / 'db.sql', 'rb') as f:
            subprocess.run(cmd, check=True, stdin=f, env=env)
      if check_files:
        path_to_exchange = DATAPATH
        backup_path = PARENTPATH / 'temp' / 'data.old'
        shutil.move(DATAPATH, backup_path)
        shutil.move(unpack_dir, DATAPATH)
        shutil.rmtree(backup_path)
    elif self.job_type == 'addition':
      school_line = school.objects.get(id = int(self.post_dict['school_nr']))
      this_school_path = SCHOOLSPATH / f'model{school_line.id}'
      frames_path = this_school_path / 'frames'
      coded_path = this_school_path / 'coded'
      renamed = {}
      if (unpack_dir / 'frames').exists():
        renamed = merge_frames_dir(unpack_dir / 'frames', frames_path)
      if (unpack_dir / 'coded').exists():
        merge_coded_dir(unpack_dir / 'coded', coded_path, renamed)
      if renamed and (unpack_dir / 'db.dat').exists():
        patch_db_dat(unpack_dir / 'db.dat', renamed)
      do_load_db = True
    elif self.job_type == 'import':
      school_line.name = file_meta['schoolname']
      if 'delegation_level' in file_meta:
        school_line.delegation_level = int(file_meta['delegation_level'])
      this_school_path = SCHOOLSPATH / f'model{school_line.id}'
      school_line.dir = str(this_school_path) + '/'
      school_line.save(update_fields=('name', 'dir', 'delegation_level', ))
      this_school_path.mkdir(parents=True, exist_ok=True)
      if check_models:
        if (unpack_dir / 'model').exists():
          shutil.rmtree(this_school_path / 'model', ignore_errors=True)
          shutil.move(unpack_dir / 'model', this_school_path / 'model')
      if check_frames:
        if (unpack_dir / 'frames').exists():
          shutil.rmtree(this_school_path / 'frames', ignore_errors=True)
          shutil.move(unpack_dir / 'frames', this_school_path / 'frames')
        if (unpack_dir / 'coded').exists():
          shutil.rmtree(this_school_path / 'coded', ignore_errors=True)
          shutil.move(unpack_dir / 'coded', this_school_path / 'coded')
      do_load_db = check_frames
    if self.job_type in ('addition', 'import', ):
      data_file = unpack_dir / 'db.dat'
      if do_load_db and data_file.exists():
        cols = ','.join(trainframe_imex)
        load = (
          rf"load data local infile '{data_file}' "
          "into table trainers_trainframe "
          "character set utf8mb4 "
          "fields terminated by 0x09 escaped by 0x5C "
          "lines terminated by 0x0A "
          f"({cols});"
        )
        cmd = [
          'mariadb',
          '--user=CAM-AI',
          f'--password={db_password}',
          '--host=localhost',
          '--database', db_database,
          '--local-infile=1',
          '--default-character-set=utf8mb4',
          '-e',
          load,
        ]
        subprocess.run(
          cmd,
          check = True,
          stdout = subprocess.DEVNULL,
          stderr = subprocess.DEVNULL,
        )
        # The export writes school = 0, so only the freshly loaded rows are
        # touched here. Nothing existing is deleted or modified:
        trainframe.objects.filter(school=0).update(school=school_line.id)
      shutil.rmtree(unpack_dir, ignore_errors=True)
    if self.job_type == 'restore':
      (path_to_exchange / 'db.sql').unlink(missing_ok=True) 
      (path_to_exchange / 'db.dat').unlink(missing_ok=True)  
      (path_to_exchange / 'upload.cfg').unlink(missing_ok=True)  
      startup_redis.set_shutdown_command(20)
      context.update({
        'code' : 0,
        'message' : 'OK, please wait one minute for restart...',
      })
    elif self.job_type == 'import':  
      context.update({
        'code' : 10,
        'message' : 'Done importing school. You can continue...',
      })
    elif self.job_type == 'addition':  
      context.update({
        'code' : 10,
        'message' : 'Done injecting school. You can continue...',
      })
    return self.render_to_response(context)
  
def logout_and_redirect(request):
  logout(request)
  return redirect('/')

class sendlogs(LoginRequiredMixin, TemplateView):
  template_name = 'tools/sendlogs.html'

  def dispatch(self, request, *args, **kwargs):
    if request.user.is_authenticated and not request.user.is_superuser:
      return(HttpResponse('No Access'))
    return(super().dispatch(request, *args, **kwargs))

  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    context.update({
      'version' : djconf.getconfig('version', 'X.Y.Z'),
      'smtp_server' : djconf.getconfig('smtp_server', forcedb=False),
      'smtp_account' : djconf.getconfig('smtp_account', forcedb=False),
    })
    return context

