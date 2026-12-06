from pathlib import Path

from decouple import config

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY  = config('SECRET_KEY', default='django-insecure-change-me-in-production')
DEBUG       = config('DEBUG', default=True, cast=bool)
ALLOWED_HOSTS = config(
    'ALLOWED_HOSTS', default='localhost,127.0.0.1',
    cast=lambda v: [s.strip() for s in v.split(',')],
)

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'drf_spectacular',
    'routing',
    'fuel',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'fuel_route_api.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'fuel_route_api.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

REST_FRAMEWORK = {
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
        'rest_framework.authentication.BasicAuthentication',
    ],
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
}

SPECTACULAR_SETTINGS = {
    'TITLE'      : 'Fuel Route API',
    'DESCRIPTION': 'Plan the cheapest fuel stops for a US road trip.',
    'VERSION'    : '1.0.0',
}

# Cache — Redis when available, in-memory fallback for local dev without Redis
REDIS_URL = config('REDIS_URL', default='')
if REDIS_URL:
    CACHES = {
        'default': {
            'BACKEND': 'django_redis.cache.RedisCache',
            'LOCATION': REDIS_URL,
            'TIMEOUT': 86400,  # 24h
            'OPTIONS': {
                'CLIENT_CLASS': 'django_redis.client.DefaultClient',
                'IGNORE_EXCEPTIONS': True,  # degrade gracefully if Redis goes down
            },
        }
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'TIMEOUT': 86400,
        }
    }

# OpenRouteService
ORS_API_KEY = config('ORS_API_KEY', default='')
ORS_PROFILE = config('ORS_PROFILE', default='driving-car')  # or driving-hgv for truck routing

# Vehicle assumptions (overridable via environment)
VEHICLE_RANGE_MILES       = config('VEHICLE_RANGE_MILES', default=500, cast=int)
VEHICLE_MPG               = config('VEHICLE_MPG', default=10, cast=float)
# Stations are placed at their city's centre, so allow some slack around the route.
MAX_STATION_DETOUR_MILES  = config('MAX_STATION_DETOUR_MILES', default=10, cast=float)
# Skip a stop unless it saves at least this much; 0 returns the strictly cheapest plan.
STOP_PENALTY_USD          = config('STOP_PENALTY_USD', default=5, cast=float)
# With an empty tank, the first stop is within this many miles of the nearest station.
FIRST_STOP_WINDOW_MILES   = config('FIRST_STOP_WINDOW_MILES', default=50, cast=float)
PLAN_CACHE_SECONDS        = config('PLAN_CACHE_SECONDS', default=3600, cast=int)

LANGUAGE_CODE = 'en-us'
TIME_ZONE     = 'UTC'
USE_I18N      = True
USE_TZ        = True

# Logging — JSON lines on stderr for the app loggers
LOG_LEVEL = config('LOG_LEVEL', default='INFO')
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'json': {'()': 'fuel_route_api.log_format.JsonFormatter'},
    },
    'handlers': {
        'console': {'class': 'logging.StreamHandler', 'formatter': 'json'},
    },
    'loggers': {
        'routing': {'handlers': ['console'], 'level': LOG_LEVEL, 'propagate': False},
        'fuel'   : {'handlers': ['console'], 'level': LOG_LEVEL, 'propagate': False},
    },
}

TEST_RUNNER = 'fuel_route_api.test_runner.OfflineTestRunner'

STATIC_URL           = 'static/'
DEFAULT_AUTO_FIELD   = 'django.db.models.BigAutoField'
