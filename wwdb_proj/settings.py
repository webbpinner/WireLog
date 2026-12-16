# Django settings for wwdb_proj project.

from pathlib import Path
import os

import django_stubs_ext

django_stubs_ext.monkeypatch()

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

from dotenv import load_dotenv

load_dotenv(BASE_DIR / ".env")

# Every setting an installer can change is read from the environment (or .env) here, by
# these helpers. .env.dist lists them all, with their defaults: a variable left blank or
# out gets the default.


def env(name, default=''):
    value = os.getenv(name)
    return default if value is None or not value.strip() else value.strip()


def env_bool(name, default=False):
    value = env(name)
    return default if not value else value.lower() in ('1', 'true', 'yes', 'on')


def env_int(name, default):
    return int(env(name, str(default)))


def env_float(name, default):
    return float(env(name, str(default)))


def env_list(name, default=''):
    return [item.strip() for item in env(name, default).split(',') if item.strip()]


def env_path(name, default):
    """A path: relative ones are from the WireLog folder (/app in the containers)."""
    path = Path(env(name, default))
    return path if path.is_absolute() else BASE_DIR / path


def env_optional_path(name):
    """A path that may be blank (blank: off), as a string: relative ones are from the WireLog folder."""
    value = env(name).strip()
    return str(BASE_DIR / value) if value and not os.path.isabs(value) else value

# URL redirect user upon successful user login
LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'home'
LOGOUT_REDIRECT_URL = 'home'


# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/4.0/howto/deployment/checklist/

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = env('DJANGO_SECRET_KEY') or None

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env_bool('DJANGO_DEBUG')

ALLOWED_HOSTS = env_list('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1')

CSRF_TRUSTED_ORIGINS = env_list('DJANGO_CSRF_TRUSTED_ORIGINS')

# Served over HTTPS (directly or behind a proxy): send cookies only over HTTPS
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE = env_bool('DJANGO_SECURE_COOKIES')
# Behind a proxy that ends HTTPS and sets X-Forwarded-Proto
if env_bool('DJANGO_BEHIND_HTTPS_PROXY'):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# How long a login lasts [s] (default two weeks)
SESSION_COOKIE_AGE = env_int('DJANGO_SESSION_COOKIE_AGE', 1209600)

# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',  # intcomma, on the home page's board
    'wwdb',
    'accounts',
    'bootstrap4',
    'bootstrap_datepicker_plus',
    'django_filters',
]

CRISPY_TEMPLATE_PACK = 'bootstrap4'

BOOTSTRAP_DATEPICKER_PLUS = {
    "datetimepicker_js_url": None,
    "datetimepicker_css_url": None,
    "momentjs_url": None,  
    "bootstrap_icon_css_url": None,  
    "app_static_url": "bootstrap_datepicker_plus/",
}

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    # Every view requires a logged-in user unless marked @login_not_required.
    'django.contrib.auth.middleware.LoginRequiredMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'wwdb_proj.urls'

TEMPLATE_CONTEXT_PROCESSORS = (
    'context_processors.cast_context',
    'context_processors.service_health_context',
)

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'context_processors.site_context',
                'context_processors.cast_context',
                'context_processors.service_health_context',
                'wwdb.navigation.section_nav',
            ],
        },
    },
]

WSGI_APPLICATION = 'wwdb_proj.wsgi.application'


# Database
# https://docs.djangoproject.com/en/4.0/ref/settings/#databases

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': env_path('WIRELOG_SQLITE_PATH', 'persistent/winchdb.db'),
    }
}

# Winch telemetry database (MySQL), written by listen_write.py.
WINCH_DATA_DB = {
    'host': env('MYSQL_HOST', '127.0.0.1'),
    'port': env_int('MYSQL_PORT', 3307),
    'user': env('MYSQL_USER', 'winch_logger'),
    'password': env('MYSQL_PASSWORD'),
    'database': env('MYSQL_DATABASE', 'winch_data'),
}

# WireLog's own tunables
# The logger rereads streams and winch settings this often [s]
WIRELOG_LOGGER_RELOAD_SECONDS = env_float('WIRELOG_LOGGER_RELOAD_SECONDS', 5)
# A winch display clock further than this from the server's is flagged [s]
WIRELOG_CLOCK_WARN_SECONDS = env_float('WIRELOG_CLOCK_WARN_SECONDS', 60)
# Live dashboard: a reading older than this is stale [s]; history each trace starts with [min]
WIRELOG_LIVE_STALE_SECONDS = env_float('WIRELOG_LIVE_STALE_SECONDS', 5)
WIRELOG_LIVE_TRACE_MINUTES = env_float('WIRELOG_LIVE_TRACE_MINUTES', 15)
# Data plots: the longest span one plot covers [days], and how long its query may run [s]
WIRELOG_CHART_MAX_DAYS = env_int('WIRELOG_CHART_MAX_DAYS', 14)
WIRELOG_CHART_QUERY_SECONDS = env_int('WIRELOG_CHART_QUERY_SECONDS', 20)
# OpenVDM and the files WireLog shares with it. Paths are as WireLog sees them; relative
# ones are from the WireLog folder.
# Blank: that part is off. Setup › Vessel shows them, read-only.
# The ship's OpenVDM web address, e.g. http://openvdm.local: the cruise form fills in from it
OPENVDM_URL = env('OPENVDM_URL').rstrip('/')
# How long each request to it may take [s]
OPENVDM_TIMEOUT = env_float('OPENVDM_TIMEOUT', 8)
# Where each cruise's report files are written, in a folder named by the cruise ID, for an
# OpenVDM collection system transfer to collect
WIRELOG_CRUISE_PACKAGE_DIR = env_optional_path('WIRELOG_CRUISE_PACKAGE_DIR')
# nav-qa-processing's <CRUISE>_1min.geoCSV, a file or a directory, {cruise} for the cruise ID:
# gives casts their positions
WIRELOG_NAV_ONE_MINUTE_PATH = env_optional_path('WIRELOG_NAV_ONE_MINUTE_PATH')
# A theme TOML for the PDF reports (the one nav-qa-processing and winch-data-processing read)
WIRELOG_REPORT_THEME_PATH = env_optional_path('WIRELOG_REPORT_THEME_PATH')


# Password validation
# https://docs.djangoproject.com/en/4.0/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization
# https://docs.djangoproject.com/en/4.0/topics/i18n/

LANGUAGE_CODE = env('DJANGO_LANGUAGE_CODE', 'en-us')

# Times are stored and shown in this zone, without conversion (USE_TZ is off). Ships keep
# UTC: change it only before any data is recorded.
TIME_ZONE = env('DJANGO_TIME_ZONE', 'UTC')

USE_I18N = True

USE_TZ = False


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/4.0/howto/static-files/

# Served under a sub-path (WIRELOG_URL_PREFIX, e.g. /wirelog): every URL WireLog makes starts
# with it. wsgi.py takes it off the requests that carry it.
URL_PREFIX = '/' + env('WIRELOG_URL_PREFIX').strip('/') if env('WIRELOG_URL_PREFIX').strip('/') else ''
FORCE_SCRIPT_NAME = URL_PREFIX or None
# Its cookies only for its own path, beside other sites on the same server name
SESSION_COOKIE_PATH = CSRF_COOKIE_PATH = f'{URL_PREFIX}/'

STATIC_URL = f'{URL_PREFIX}/static/'
STATIC_ROOT = os.path.join(BASE_DIR, 'root')
STATICFILES_DIRS =[
    os.path.join(BASE_DIR / 'static'),
    ]

MEDIA_URL = f'{URL_PREFIX}/media/'
MEDIA_ROOT = BASE_DIR / 'persistent' / 'media'

# Default primary key field type
# https://docs.djangoproject.com/en/4.0/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'timestamp': {
            'format': '{asctime} {levelname} {message}',
            'style': '{',
        },
    },
    'handlers': {
        # In persistent/, so it outlives a new container; 10 MB, then five older files
        'file': {
            'level': env('DJANGO_LOG_LEVEL', 'INFO').upper(),
            'class': 'logging.handlers.RotatingFileHandler',
            'formatter': 'timestamp',
            'filename': env_path('DJANGO_LOG_FILE', 'persistent/wirelog.log'),
            'maxBytes': 10 * 1024 * 1024,
            'backupCount': 5,
            'delay': True,  # opened when first written, so building the image needs no persistent/
        },
    },
    'loggers': {
        '': {
            'handlers': ['file'],
            'level': env('DJANGO_LOG_LEVEL', 'INFO').upper(),
            'propagate': True,
        },
    },
}
