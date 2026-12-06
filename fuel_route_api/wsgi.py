"""
WSGI config for fuel_route_api project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'fuel_route_api.settings')

application = get_wsgi_application()

# Warm the station index (CSV parse + numpy arrays) so the first request is fast.
try:
    from fuel.optimizer import get_index

    get_index()
except Exception:  # pragma: no cover - never block startup on the warm-up
    import logging

    logging.getLogger('fuel').warning('Station index warm-up skipped', exc_info=True)
