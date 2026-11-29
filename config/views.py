# config/views.py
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
from socket import gaierror
from importlib import reload
from threading import Thread
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic.base import TemplateView
from django.views.generic.edit import FormView
from django.conf import settings
from django.core.mail import send_mail
from django.core.mail.backends.smtp import EmailBackend
from django.http import HttpResponseRedirect, HttpResponse
from django.shortcuts import redirect
from tools.l_tools import djconf
from tools.l_break import break_type, BR_LONG
from startup.redis import my_redis as startup_redis
from tools.l_smtp import l_smtp, l_msg
from access.c_access import access
from eventers.event_counts import add_event_counts
from schools.image_counts import add_image_counts
from streams.models import stream
from core.models import plugin as plugin_db
from tf_workers.models import school
from schools.c_schools import get_taglist
from schools.models import tag as dbtag
import core.plugin_conf
from .forms import smtp_form

test_email = ''

class myTemplateView(LoginRequiredMixin, TemplateView):

  def dispatch(self, request, *args, **kwargs):
    if request.user.is_authenticated and not request.user.is_superuser:
      return(HttpResponse('No Access'))
    return(super().dispatch(request, *args, **kwargs))

class myFormView(LoginRequiredMixin, FormView):

  def dispatch(self, request, *args, **kwargs):
    if request.user.is_authenticated and not request.user.is_superuser:
      return(HttpResponse('No Access'))
    return(super().dispatch(request, *args, **kwargs))

class config(myTemplateView):
  template_name = 'config/config.html'

  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    context.update({
      'version' : djconf.getconfig('version', 'X.Y.Z'),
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
    })
    if 'open' in kwargs:
      context.update({
        'open' : kwargs['open'], 
        'info' : kwargs['info'], 
      })
    else:
      context.update({
        'open' : '', 
        'info' : '', 
      }) 
    return context

class smtp(myFormView):
  template_name = 'config/smtp.html'
  form_class = smtp_form
  success_url = '/config/config/smtp/success/'
  
  def get(self, request, *args, **kwargs):
    return super().get(request, *args, **kwargs)
    
  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    context.update({'info': self.kwargs.get('info', '')})
    return context
  
  def get_initial(self):
    return {
      'server' : djconf.getconfig('smtp_server', forcedb=False),
      'account' : djconf.getconfig('smtp_account', forcedb=False),
      'password' : '****', 
      'port' : djconf.getconfigint('smtp_port', forcedb=False),
      'email' : djconf.getconfig('smtp_email', forcedb=False),
      'test_email' : test_email, 
    }
    
  def get_form(self, form_class=None):
    form_data = self.request.session.get('form_data')
    form_errors = self.request.session.get('form_errors')
    if form_class is None:
      form_class = self.get_form_class()
    if form_data:
      form = form_class(data=form_data)
      del self.request.session['form_data']
      if form_errors:
        for field, messages in form_errors.items():
          for message in messages:
            form.add_error(field, message)
        del self.request.session['form_errors']
      return form
    return super().get_form(form_class)
     
  def form_invalid(self, form): 
    self.request.session['form_data'] = self.request.POST.dict()
    self.request.session['form_errors'] = form.errors
    return HttpResponseRedirect('/config/config/smtp/error/')
    
  def form_valid(self, form):
    global test_email
    test_email = form.cleaned_data['test_email']
    if test_email:
      if form.cleaned_data['password'] == '****':
        mailpassword = djconf.getconfig('smtp_password', forcedb=False)
      else:
        mailpassword = form.cleaned_data['password']  
      sender_email = 'CAM-AI SMTP Email Test<' + form.cleaned_data['email'] + '>'
      tested_server =  {
        'host' : form.cleaned_data['server'],
        'port' : form.cleaned_data['port'],
        'user' : form.cleaned_data['account'],
        'password' : mailpassword,
        'sender_email' : sender_email,
      }  
      my_smtp = l_smtp(**tested_server)
      my_msg = l_msg(
        sender_email,
        test_email,
        'CAM-AI Testmail',
        'The sending was successful, the settings are correct.',
      )
      loop = asyncio.new_event_loop()
      asyncio.set_event_loop(loop)
      loop.run_until_complete(my_smtp.async_init())
      if loop.run_until_complete(my_smtp.is_connected()):
        loop.run_until_complete(my_smtp.sendmail(sender_email, test_email, my_msg))
      loop.run_until_complete(my_smtp.quit())
      loop.close()
      if my_smtp.result_code:  
        if my_smtp.result_code == 1:
          form.add_error('server', str(my_smtp.result_code) + ': ' + my_smtp.answer)
        elif my_smtp.result_code == 2:
          form.add_error('server', str(my_smtp.result_code) + ': ' + my_smtp.answer)
        elif my_smtp.result_code == 3:
          form.add_error('port', str(my_smtp.result_code) + ': ' + my_smtp.answer)
        elif my_smtp.result_code == 4:
          form.add_error('account', str(my_smtp.result_code) + ': ' + my_smtp.answer)
        elif my_smtp.result_code == 5:
          form.add_error('server', str(my_smtp.result_code) + ': ' + my_smtp.answer)
        elif my_smtp.result_code == 6:
          form.add_error('server', str(my_smtp.result_code) + ': ' + my_smtp.answer)
        elif my_smtp.result_code == 10001:
          form.add_error('account', str(my_smtp.result_code) + ': ' + my_smtp.answer)
        else: 
          form.add_error('server', str(my_smtp.result_code) + ': ' + my_smtp.answer)
        return self.form_invalid(form)
    changes = {}
    for item in form.cleaned_data.items():
      if item[0] == 'server':
        if item[1] != djconf.getconfig('smtp_server', forcedb=False):
          djconf.setconfig('smtp_server', item[1])
          changes['smtp_server'] = item[1]
      elif item[0] == 'account':
        if item[1] != djconf.getconfig('smtp_account', forcedb=False):
          djconf.setconfig('smtp_account', item[1])
          changes['smtp_account'] = item[1]
      elif item[0] == 'password':
        if item[1] != '****':
          djconf.setconfig('smtp_password', item[1])
          changes['smtp_password'] = item[1]
      elif item[0] == 'port':
        if item[1] != djconf.getconfigint('smtp_port', forcedb=False):
          djconf.setconfigint('smtp_port', item[1])
          changes['smtp_port'] = item[1]
      elif item[0] == 'email':
        if item[1] != djconf.getconfig('smtp_email', forcedb=False):
          djconf.setconfig('smtp_email', item[1])
          changes['smtp_email'] = item[1]
    if changes:
      sourcefile = open('camai/passwords.py', 'r')
      targetfile = open('camai/passwords.py-new', 'w')  
      for line in sourcefile:
        for item in changes.items():
          if line.startswith(item[0]):
            if isinstance(item[1], str):
              line = item[0] + ' = ' + repr(item[1]) + '\n'
            else:  
              line = item[0] + ' = ' + str(item[1]) + '\n'
        targetfile.write(line) 
      sourcefile.close()
      targetfile.close()
      os.remove('camai/passwords.py')
      os.rename('camai/passwords.py-new', 'camai/passwords.py') 
    return super().form_valid(form)

class tags(myTemplateView):
  template_name = 'config/tags.html'
  
  def __init__(self, *args, **kwargs):
    self.default_list = get_taglist(1)
    super().__init__(*args, **kwargs)
    
  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    school_list = []
    for item in access.filter_items(
      school.objects.filter(active=True), 'S', self.request.user, 'W'
    ):
      if item.id > 1:
        s_item = {'school': item, }
        tag_list = get_taglist(item.id)
        t_list = []
        for i in range(10):
          t_item = {
            'idx' : i + 1, 
            'tag' : tag_list[i], 
            'default' : self.default_list[i], 
          }
          t_list.append(t_item)
        s_item['tags'] = t_list  
        school_list.append(s_item)
    
    context.update({
      'school_list' : school_list,  
      'defaults' : self.default_list,
    })
    return context
  
  def post(self, request, *args, **kwargs):
    school_nr = int(request.POST['school_id'])
    if access.check('S', school_nr, request.user, 'W'):
      i = 1
      non_standard_list = []
      while (index := 'Item ' + str(i)) in request.POST:
        if request.POST[index] != self.default_list[i-1].description:
          new_name = request.POST[index].lower().replace('(s)', '')[:10]
          new_description = request.POST[index][:20]
          non_standard_list.append((i, new_name, new_description)) 
        i += 1
      dbtag.objects.filter(school = school_nr).delete()
      for item in non_standard_list:
        new_line = dbtag(
          name = item[1],
          description = item[2],
          school = school_nr,
          replaces = item[0],
        )
        new_line.save()
      return redirect('/config/config/tags/none/')
    else:
      return(HttpResponse('No Access'))

class plugins(myTemplateView):
  template_name = 'config/plugins.html'
  def __init__(self, *args, **kwargs):
    self.stream_list = stream.objects.filter(active = True)
    super().__init__(*args, **kwargs)
    
  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    context.update({
      'stream_list' : self.stream_list,  
      'det_plugin_list' : plugin_db.objects.filter(type = 'D'), 
      'alarm_plugin_list' : plugin_db.objects.filter(type = 'A'),  
    })
    return context
  
  def post(self, request, *args, **kwargs):
    changed = []
    for s_item in self.stream_list:
      if access.check('D', s_item, request.user, 'W'):
        plugin_id = request.POST.get(f'det_plugin_{s_item.id}')
        if plugin_id and int(plugin_id) != s_item.det_plugin_id:
          stream.objects.filter(id=s_item.id).update(det_plugin_id=plugin_id)
          changed.append(s_item.id)
      if access.check('E', s_item, request.user, 'W'):
        plugin_id = request.POST.get(f'alarm_plugin_{s_item.id}')
        if plugin_id and int(plugin_id) != s_item.eve_alarm_plugin_id:
          stream.objects.filter(id=s_item.id).update(eve_alarm_plugin_id=plugin_id)
          changed.append(s_item.id)
    if changed:
      # Plugins are loaded when the stream starts, so the changed streams are
      # restarted. The startup process handles one stream at a time and checks
      # every 10 s, so this runs in the background.
      Thread(target = restart_streams, args = (sorted(set(changed)), ),
        daemon = True).start()
    return redirect('/config/config/plugins/none/')

def restart_streams(stream_ids):
  for stream_id in stream_ids:
    while startup_redis.get_start_stream_busy():
      break_type(BR_LONG)
    startup_redis.set_start_stream_busy(stream_id)
