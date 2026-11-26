from .facebook import FacebookAgent
from .instagram import InstagramAgent

AGENTS = {
    "facebook": FacebookAgent(),
    "instagram": InstagramAgent(),
}
