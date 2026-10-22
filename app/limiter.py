"""One shared rate limiter for every route, so limits and storage are consistent."""

from slowapi import Limiter
from slowapi.util import get_remote_address

limiter = Limiter(key_func=get_remote_address)
