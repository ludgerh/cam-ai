# schools/image_counts.py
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

from django.db.models import Count
from trainers.models import trainframe

def add_image_counts(schoollist):
  """
  Sets all_images (images stored in the school, not deleted) on each school
  of the list. Returns the list for use in a context dict.
  """
  counts = dict(trainframe.objects.filter(
    school__in = [item.id for item in schoollist],
    deleted = False,
  ).values('school').annotate(images = Count('id')).values_list('school', 'images'))
  for item in schoollist:
    item.all_images = counts.get(item.id, 0)
  return(schoollist)
