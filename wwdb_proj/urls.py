#wwdb_proj URL Configuration

from django.contrib import admin
from django.urls import get_script_prefix, include, path
from django.contrib.auth.decorators import login_not_required
from django.http import HttpResponsePermanentRedirect
from django.views.generic import RedirectView
from django.conf import settings
from django.urls import re_path
from django.views.static import serve

from wwdb import views as wwdb_views


def media(request, path):
    """An uploaded file, from MEDIA_ROOT as it is now."""
    return serve(request, path, document_root=settings.MEDIA_ROOT)


@login_not_required
def moved_from_wwdb(request, rest):
    """WireLog's pages were under /wwdb/ until December 2026: bookmarks and kiosks still use it.
    Public, so a kiosk's home page needs no login; the page it moves to asks if it should."""
    query = request.META.get('QUERY_STRING', '')
    return HttpResponsePermanentRedirect(get_script_prefix() + rest + (f'?{query}' if query else ''))


urlpatterns = [
    # Public, like the home page it points to.
    path('', login_not_required(RedirectView.as_view(pattern_name='home', permanent=False))),
    path('admin/', admin.site.urls),
    # Log out from a link (Django's own logout, below, takes only a POST)
    path('accounts/logout/', wwdb_views.custom_logout, name='logout'),
    path('accounts/', include('django.contrib.auth.urls')),
    path('accounts/', include('accounts.urls')),
    # Uploaded files, e.g. break test reports. Signed-in users only
    # (LoginRequiredMiddleware); gunicorn and whitenoise don't serve them.
    re_path(r'^media/(?P<path>.*)$', media),
    re_path(r'^wwdb/(?P<rest>.*)$', moved_from_wwdb),
    # WireLog's own pages, at the root: /home/, /casts/, /configuration/ ...
    path('', include('wwdb.urls')),
]
