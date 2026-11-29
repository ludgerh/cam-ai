# eventers/event_counts.py
"""
Copyright (C) 2026 by the CAM-AI team, info@cam-ai.de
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

from django.db.models import Count, Q
from .models import event

def add_event_counts(streamlist):
  """
  Sets new_events (not yet sent to the school) and all_events on each stream
  of the list, counted like the event page (seteventpage in schools/consumers.py).
  Returns the list for use in a context dict.
  """
  counts = {
    item['camera_id'] : item for item in event.objects.filter(
      camera_id__in = [item.id for item in streamlist],
      xmax__gt = -1,
      deleted = False,
    ).values('camera_id').annotate(
      all_events = Count('id'),
      new_events = Count('id', filter = Q(done = False)),
    )
  }
  for item in streamlist:
    line = counts.get(item.id)
    item.new_events = line['new_events'] if line else 0
    item.all_events = line['all_events'] if line else 0
  return(streamlist)
