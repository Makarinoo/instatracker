"""A deterministic fake Instagram served through ``httpx.MockTransport`` (tests and demo mode).

It answers the same HTTP endpoints, parameters, pagination tokens and error
payloads as ``ig_client`` (whose ENDPOINTS constants it imports), so the real
``IGClient`` runs unmodified against it — including the cookies, CSRF and
X-IG-App-ID checks, the HTML app shell of unknown routes and the GraphQL
errors of unknown doc_ids. Everything derives from the seed: two worlds built
and driven by the same calls are identical.

Fake avatars and thumbnails point to ``*.invalid`` hosts (RFC 2606): fake data
can never make anything contact the network.
"""
from __future__ import annotations

import base64
import json
import random
import re
import string
import threading
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import parse_qsl, quote

import httpx

from . import ig_client as ig
from . import util
from .pacing import Pacer
from .session_store import Session

ME_PK = "1000"
ME_USERNAME = "demo.utilisateur"
ERROR_KINDS = ("rate_limited", "login_required", "checkpoint", "truncate")
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/142.0.0.0 Safari/537.36 Edg/142.0.0.0")
DAY = 86_400
YEAR = 365 * DAY
_LIST_ROUTES = ("followers", "following")

# --------------------------------------------------------------------------- #
# French-looking names (usernames are derived without accents)
# --------------------------------------------------------------------------- #
FIRST_NAMES = (
    "Camille", "Léa", "Chloé", "Manon", "Inès", "Jade", "Louise", "Emma", "Zoé", "Lina", "Sarah", "Juliette",
    "Clémence", "Anaïs", "Margaux", "Océane", "Maëlle", "Noémie", "Élodie", "Agathe", "Romane", "Ambre",
    "Mathilde", "Salomé", "Héloïse", "Lucie", "Pauline", "Marine", "Justine", "Charlotte", "Alice", "Rose",
    "Jeanne", "Eva", "Nina", "Lou", "Mila", "Victoire", "Capucine", "Aurélie", "Thomas", "Lucas", "Hugo",
    "Théo", "Nathan", "Louis", "Gabriel", "Arthur", "Jules", "Raphaël", "Léo", "Tom", "Maxime", "Antoine",
    "Baptiste", "Clément", "Mathis", "Enzo", "Noah", "Adam", "Paul", "Victor", "Martin", "Quentin", "Romain",
    "Julien", "Alexandre", "Nicolas", "Benoît", "Jérôme", "Sébastien", "Loïc", "Mehdi", "Yanis", "Rayan",
    "Karim", "Sofiane", "Bastien", "Florian", "Valentin", "Aurélien", "Gaëtan", "Mathéo", "Timothée", "Éloi",
    "Côme", "Anatole", "Amine", "Ibrahim", "Yasmine", "Fatou", "Aïcha", "Kenza", "Soraya", "Bérénice",
)
LAST_NAMES = (
    "Martin", "Bernard", "Dubois", "Thomas", "Robert", "Richard", "Petit", "Durand", "Leroy", "Moreau",
    "Simon", "Laurent", "Lefèvre", "Michel", "Garcia", "David", "Bertrand", "Roux", "Vincent", "Fournier",
    "Morel", "Girard", "André", "Mercier", "Dupont", "Lambert", "Bonnet", "François", "Martinez", "Legrand",
    "Garnier", "Faure", "Rousseau", "Blanc", "Guérin", "Muller", "Henry", "Roussel", "Perrin", "Morin",
    "Mathieu", "Clément", "Gauthier", "Dumont", "Lopez", "Fontaine", "Chevalier", "Robin", "Masson",
    "Sanchez", "Gérard", "Nguyen", "Boyer", "Denis", "Lemaire", "Duval", "Joly", "Gautier", "Roger", "Roche",
    "Noël", "Meyer", "Meunier", "Pérez", "Marchand", "Dufour", "Blanchard", "Barbier", "Brun", "Dumas",
    "Brunet", "Schmitt", "Leroux", "Colin", "Fernandez", "Renard", "Arnaud", "Caron", "Aubert", "Giraud",
    "Leclerc", "Vidal", "Bourgeois", "Renaud", "Lemoine", "Picard", "Gaillard", "Lacroix", "Dupuis",
    "Olivier", "Hubert", "Rivière", "Le Gall", "Moulin", "Berger", "Lecomte", "Ménard", "Fleury",
    "Deschamps", "Carpentier", "Maillard", "Aubry", "Prévost", "Poirier", "Charpentier", "Huet", "Benali",
    "Diallo", "Haddad", "Traoré", "Rossi", "Ferreira", "Da Costa", "Kowalski", "Marty", "Cousin",
)
HOBBIES = ("photo", "voyage", "run", "cuisine", "music", "art", "design", "moto", "surf", "ski", "yoga", "rando",
           "food", "cine", "lecture", "danse", "foot", "basket", "velo", "jardin", "gaming", "dessin", "climb")
CITIES = ("Paris", "Lyon", "Marseille", "Bordeaux", "Nantes", "Lille", "Toulouse", "Rennes", "Nice", "Montpellier",
          "Strasbourg", "Grenoble", "Annecy", "Brest", "Dijon", "Tours", "Angers", "Biarritz")
EMOJIS = ("✨", "🌸", "📸", "⚽", "🎶", "🌊", "☀️", "🌿", "🇫🇷", "🏔️", "🐾", "💫", "🎨", "🍕", "🌻", "🚲", "🏄", "☕", "📚",
          "🌙", "🦋", "🎸")
JOBS = ("Photographe", "Étudiante", "Étudiant", "Graphiste", "Infirmière", "Développeur", "Pâtissière",
        "Prof de yoga", "Architecte", "Coach sportif", "Illustratrice", "Barista")
BIOS = ("📍 {city} | Photo & voyages", "Café ☕ • Rando 🏔️ • Bouquins 📚", "Étudiante en design 🎨 — {city}",
        "Papa de deux loulous 👶👶", "Runner 🏃 | Semi-marathon de {city} 2026", "Cuisine maison & bons plans 🍝",
        "Toujours partant pour un concert 🎶", "Ici pour les copains 🫶", "Amoureuse des chats 🐱 et du thé 🍵",
        "", "", "")
BRAND_PREFIXES = {"maison": "Maison", "atelier": "Atelier", "studio": "Studio", "editions": "Éditions",
                  "festival": "Festival", "radio": "Radio", "galerie": "Galerie", "theatre": "Théâtre",
                  "cafe": "Café", "librairie": "Librairie", "brasserie": "Brasserie", "collectif": "Collectif"}
BRAND_NOUNS = {"lumiere": "Lumière", "aurore": "Aurore", "saphir": "Saphir", "azur": "Azur", "boreal": "Boréal",
               "ondes": "Ondes", "etoile": "Étoile", "phare": "Phare", "lavande": "Lavande", "olivier": "Olivier",
               "mistral": "Mistral", "horizon": "Horizon", "cerise": "Cerise", "embruns": "Embruns",
               "papillon": "Papillon", "minuit": "Minuit"}
CAPTIONS = ("Coucher de soleil sur la côte 🌅", "Petit déj' du dimanche 🥐☕", "Randonnée au bord du lac 🏔️💙",
            "Nouvelle coupe, nouveau moi ✂️", "Concert incroyable hier soir 🎶🔥", "Les vacances, déjà finies ? 😢",
            "Bon anniversaire à moi 🎂", "Balade à vélo le long du canal 🚲", "Expo photo à {city} 📸",
            "Le chat a encore volé ma place 🐱", "Pique-nique entre amis 🧺", "Première neige ❄️",
            "Brunch improvisé 🥞", "Soirée jeux de société 🎲", "Marché de Noël 🎄", "Week-end à {city} 🍷",
            "Session surf 🌊🏄", "Les copains d'abord ❤️", "Fête de la musique 🎸", "Rentrée en douceur 📚")
COMMENTS = ("Trop beau 😍", "Magnifique !", "J'adore 🔥", "Quelle vue 😮", "Bravo !! 👏", "Superbe photo 📸",
            "On y retourne quand ? 😄", "Canon 😎", "Trop stylé", "❤️❤️❤️", "Wow 🤩", "Ça donne envie !",
            "Sublime ✨", "Haha génial 😂", "Joyeux anniversaire 🎉", "Tu me manques 🥺", "Incroyable cet endroit",
            "Belle lumière 🌅", "Je valide 👌", "Trop mignon 🥰")
OWNER_REPLIES = ("Merci ❤️", "Merci beaucoup 🙏", "Haha oui 😄", "Avec plaisir !")
_SHORTCODE_ALPHABET = string.ascii_uppercase + string.ascii_lowercase + string.digits + "-_"

APP_SHELL_404 = ('<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><title>Page introuvable • Instagram'
                 '</title></head><body><div id="splash-screen"></div><script type="application/json">{}</script>'
                 '</body></html>')
CSRF_403 = "<!DOCTYPE html><html><body><h1>403 Forbidden</h1><p>CSRF verification failed.</p></body></html>"


def _ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower().replace(" ", "").replace("'", "")


def _token(rng: random.Random, length: int) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(rng.choice(alphabet) for _ in range(length))


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).decode().rstrip("=")


def _unb64(token: str) -> dict | None:
    try:
        data = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _shortcode(number: int) -> str:
    code = ""
    while number:
        number, rest = divmod(number, 64)
        code = _SHORTCODE_ALPHABET[rest] + code
    return code or "A"


def _fbid(pk: str) -> str:
    """A Facebook-style id, like the "id" field of newer GraphQL answers (NOT the Instagram pk)."""
    return f"17841{int(pk) % 10 ** 11:011d}"


def _parse_cookies(header: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in header.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name:
            cookies.setdefault(name, value)
    return cookies


def _route_regex(template: str) -> re.Pattern:
    pattern = re.escape(template)
    pattern = pattern.replace(re.escape("{user_id}"), r"(?P<user_id>\d+)")
    pattern = pattern.replace(re.escape("{media_id}"), r"(?P<media_id>\d+)(?:_\d+)?")
    return re.compile(f"^{pattern}$")


_ROUTES: tuple[tuple[str, str, re.Pattern], ...] = (
    ("followers", "GET", _route_regex(ig.FOLLOWERS_PATH)),
    ("following", "GET", _route_regex(ig.FOLLOWING_PATH)),
    ("user_info", "GET", _route_regex(ig.USER_INFO_PATH)),
    ("web_form_data", "GET", _route_regex(ig.WEB_FORM_DATA_PATH)),
    ("topsearch", "GET", _route_regex(ig.TOPSEARCH_PATH)),
    ("feed", "GET", _route_regex(ig.FEED_PATH)),
    ("likers", "GET", _route_regex(ig.LIKERS_PATH)),
    ("comments", "GET", _route_regex(ig.COMMENTS_PATH)),
    ("graphql_query", "POST", _route_regex(ig.GRAPHQL_QUERY_PATH)),
    ("graphql_web", "POST", _route_regex(ig.GRAPHQL_WEB_PATH)),
)
_QUERY_BY_DOC_ID = {doc_id: q for q in ig.GRAPHQL_QUERIES for doc_id in q.doc_ids}


# --------------------------------------------------------------------------- #
# World objects
# --------------------------------------------------------------------------- #
@dataclass
class FakeAccount:
    pk: str
    username: str
    full_name: str = ""
    is_private: bool = False
    is_verified: bool = False
    biography: str = ""
    active: bool = True

    @property
    def profile_pic_url(self) -> str:
        return f"https://scontent.fake.invalid/v/t51.2885-19/{self.pk}_s150x150.jpg"


@dataclass
class FakePost:
    pk: str
    owner_pk: str
    taken_at: int
    caption: str = ""
    media_type: int = 1                                                  # 1 photo, 2 video, 8 carousel
    likers: list[str] = field(default_factory=list)                     # most recent like first
    comments: list[tuple[str, str, int]] = field(default_factory=list)  # (author pk, text, ts), newest first
    likes_hidden: bool = False

    @property
    def media_id(self) -> str:
        return f"{self.pk}_{self.owner_pk}"

    @property
    def code(self) -> str:
        return _shortcode(int(self.pk))


@dataclass
class _Injection:
    kind: str
    skip: int     # matching requests still let through before triggering
    times: int    # remaining triggers


class FakeInstagram:
    """A simulated Instagram world (docs/SPEC.md §4.4)."""

    page_size: int = 25            # users per list page (server-side cap)
    comment_page_size: int = 15

    def __init__(self, seed: int = 42):
        self.seed = seed
        self._rng = random.Random(seed)
        self._lock = threading.RLock()
        self._accounts: dict[str, FakeAccount] = {}
        self._usernames: dict[str, str] = {}                 # username -> pk (kept while deactivated)
        self._followers: dict[str, dict[str, int]] = {}      # followee -> {follower: ts}, oldest first
        self._following: dict[str, dict[str, int]] = {}      # follower -> {followee: ts}, oldest first
        self._materialized: set[str] = set()                 # accounts whose own lists are final
        self._posts: dict[str, FakePost] = {}
        self._posts_by_owner: dict[str, list[str]] = {}      # newest first
        self._pending: dict[str, int] = {}                   # my unanswered follow requests: pk -> ts
        self._unfollowed_by_me: list[tuple[str, int]] = []   # (username, ts)
        self._planned_unfollows: list[tuple[int, str, str]] = []   # (day, follower, followee)
        self._cyclers: dict[str, int] = {}                   # serial follow/unfollow account -> next follow day
        self._watched: list[str] = []
        self._injections: list[_Injection] = []
        self._pending_set_cookies: list[str] = []
        self._last_tick = 0
        self.day = 0
        self.created_ts = int(util.utcnow().timestamp())
        self.request_count = 0
        self.request_log: list[tuple[str, str]] = []         # (method, path) — no cookies, no query
        self.received_claims: list[str] = []                 # X-IG-WWW-Claim of each API request
        self.retired: set[str] = set()   # route names ("feed"...), "graphql:<key>" or doc_ids answering as removed
        # Real Instagram recomputes the ranking of OTHER people's lists for every page (verified
        # 2026-11-09): paging by offset then repeats some accounts and skips others.
        self.unstable_lists = False
        self.unstable_jitter = 12.0
        self.retry_after: int | None = None                  # Retry-After of injected rate limits
        secrets = random.Random(f"{seed}:secrets")
        self._sessionid = self._new_sessionid(secrets)
        self._csrftoken = _token(secrets, 32)
        self._mid = "aW" + _token(secrets, 26)
        self._ig_did = "-".join(_token(secrets, n).upper() for n in (8, 4, 4, 4, 12))
        self._datr = _token(secrets, 24)
        self._www_claim = "hmac.AR" + _token(secrets, 46)
        self._fb_dtsg = "NAf" + _token(secrets, 40) + ":17:1762000000"
        self._lsd = _token(secrets, 22)
        self._eimu = _fbid(ME_PK)
        self.me_pk = ME_PK
        self._create(ME_PK, ME_USERNAME, full_name="Utilisateur Démo ✨",
                     biography="Compte de démonstration d'InstaTracker 👋")
        self._materialized.add(ME_PK)

    # ------------------------------------------------------------------ #
    # Demo world
    # ------------------------------------------------------------------ #
    @classmethod
    def demo_world(cls, seed: int = 7) -> "FakeInstagram":
        """Me = 'demo.utilisateur' (pk '1000'), ~620 followers / ~540 following, 25 verified
        followings, 18 posts; watched candidates 'lea.voyages', 'studio.pixel', 'marc.prive'
        (private, followed) and 'secret.garden' (private, not followed); ~2500 accounts."""
        world = cls(seed)
        with world._lock:
            world._populate_demo(random.Random(f"{seed}:demo"))
        return world

    def _populate_demo(self, r: random.Random) -> None:
        me = self.me_pk
        lea = self._create(self._new_pk(r), "lea.voyages", full_name="Léa Moreau 🌍✈️",
                           biography="Voyages, cafés et couchers de soleil ☀️ | 📍 Lyon").pk
        studio = self._create(self._new_pk(r), "studio.pixel", full_name="Studio Pixel 📸",
                              biography="Studio photo & vidéo à Nantes — réservations en DM 📩").pk
        marc = self._create(self._new_pk(r), "marc.prive", full_name="Marc Dubois", is_private=True,
                            biography="🏃 Trail & montagne").pk
        garden = self._create(self._new_pk(r), "secret.garden", full_name="Le Jardin Secret 🌿", is_private=True,
                              biography="Compte privé 🌱").pk
        self._watched = [lea, studio, marc, garden]
        self._materialized.update(self._watched)
        verified = [self._create_brand(r) for _ in range(40)]
        people = [self._create_person(r) for _ in range(2500 - 5 - 40)]
        mutual, fans, nfb, others = people[:376], people[376:616], people[616:752], people[752:]

        edges: set[tuple[str, str]] = set()

        def add(followers: Iterable[str], followee: str) -> None:
            edges.update((f, followee) for f in followers)

        def adds(follower: str, followees: Iterable[str]) -> None:
            edges.update((follower, g) for g in followees)

        add(mutual + fans + [lea, marc] + verified[:2], me)                    # 620 followers
        adds(me, mutual + nfb + verified[:25] + [lea, studio, marc])           # 540 following
        taken = {me, marc}
        lea_followers = [me, marc] + _pick(r, mutual + fans, 110, taken) + _pick(r, nfb, 30, taken) \
            + _pick(r, others, 288, taken)
        add(lea_followers, lea)
        taken = {me}
        adds(lea, [me] + _pick(r, lea_followers[2:], 120, taken) + _pick(r, mutual + nfb, 60, taken)
             + _pick(r, others, 199, taken))
        taken = {me}
        add([me] + _pick(r, mutual + fans, 150, taken) + _pick(r, others, 629, taken), studio)
        adds(studio, _pick(r, others + verified[25:], 150, set()))
        taken = {me}
        marc_followers = [me] + _pick(r, mutual + fans, 70, taken) + _pick(r, others, 139, taken)
        add(marc_followers, marc)
        taken = {me, lea}
        adds(marc, [me, lea] + _pick(r, marc_followers[1:], 90, taken) + _pick(r, mutual + nfb, 50, taken)
             + _pick(r, others, 118, taken))
        add(_pick(r, others, 150, set()), garden)
        adds(garden, _pick(r, others, 180, set()))
        self._insert_history(sorted(edges), r)

        # My follow requests waiting for an answer, and accounts I unfollowed recently.
        self._pending[garden] = self.created_ts - r.randint(5, 30) * DAY
        private_others = [pk for pk in others if self._accounts[pk].is_private and pk not in self._followers[me]]
        for pk in _pick(r, private_others, 3, set()):
            self._pending[pk] = self.created_ts - r.randint(10, 200) * DAY
        for pk in _pick(r, [p for p in others if p not in self._following[me]], 6, set()):
            self._unfollowed_by_me.append((self._accounts[pk].username, self.created_ts - r.randint(61, 200) * DAY))
        self._unfollowed_by_me.sort(key=lambda item: item[1])

        # Accounts that will follow then unfollow me again and again.
        not_following = [pk for pk in others if pk not in self._followers[me]]
        for pk in _pick(r, not_following, 3, set()):
            self._cyclers[pk] = r.randint(1, 6)

        # Posts with likers and comments.
        outside = _pick(r, [p for p in others if p not in self._followers[me]], 25, set())
        self._make_posts(r, me, 18, extra_likers=outside, hidden_index=5)
        for pk, count in ((lea, 12), (studio, 15), (marc, 9), (garden, 6)):
            self._make_posts(r, pk, count, extra_likers=_pick(r, others, 10, set()),
                             hidden_index=3 if pk == lea else None)

    def _create_person(self, r: random.Random) -> str:
        first, last = r.choice(FIRST_NAMES), r.choice(LAST_NAMES)
        f, l = _ascii(first), _ascii(last)
        pattern = r.random()
        if pattern < 0.25:
            base = f"{f}.{l}"
        elif pattern < 0.40:
            base = f"{f}_{l}"
        elif pattern < 0.52:
            base = f"{f}{l[0]}{r.randint(1, 99)}"
        elif pattern < 0.62:
            base = f"{f}.{r.choice(HOBBIES)}"
        elif pattern < 0.70:
            base = f"{l}.{f}"
        elif pattern < 0.78:
            base = f"{f}{r.randint(1990, 2009)}"
        elif pattern < 0.86:
            base = f"_{f}.{l[:4]}_"
        elif pattern < 0.93:
            base = f"{f}.{l}.{_ascii(r.choice(CITIES))}"
        else:
            base = f"{f}{l}"
        roll = r.random()
        full_name = "" if roll < 0.07 else first if roll < 0.15 else f"{first} {last}"
        if full_name and r.random() < 0.05:
            full_name += f" | {r.choice(JOBS)}"
        if full_name and r.random() < 0.18:
            full_name += f" {r.choice(EMOJIS)}"
        bio = r.choice(BIOS).format(city=r.choice(CITIES))
        return self._create(self._new_pk(r), self._free_username(base, r), full_name=full_name,
                            is_private=r.random() < 0.3, biography=bio).pk

    def _create_brand(self, r: random.Random) -> str:
        if r.random() < 0.65:
            prefix, noun = r.choice(list(BRAND_PREFIXES)), r.choice(list(BRAND_NOUNS))
            base, name = f"{prefix}.{noun}", f"{BRAND_PREFIXES[prefix]} {BRAND_NOUNS[noun]}"
            if r.random() < 0.3:
                city = r.choice(CITIES)
                base, name = f"{base}.{_ascii(city)}", f"{name} {city}"
        else:
            first, last = r.choice(FIRST_NAMES), r.choice(LAST_NAMES)
            base, name = f"{_ascii(first)}.{_ascii(last)}.officiel", f"{first} {last}"
        if r.random() < 0.3:
            name += f" {r.choice(EMOJIS)}"
        return self._create(self._new_pk(r), self._free_username(base, r), full_name=name, is_verified=True,
                            biography=f"Compte officiel ✔️ | {r.choice(CITIES)}").pk

    def _make_posts(self, r: random.Random, owner: str, count: int, *, extra_likers: list[str],
                    hidden_index: int | None) -> None:
        followers = list(self._followers.get(owner, {}))
        weights = {}
        for pk in followers:
            x = r.random()
            weights[pk] = 0.0 if x < 0.45 else r.uniform(0.45, 0.9) if x > 0.88 else r.uniform(0.03, 0.25)
        weights.update({pk: 0.3 for pk in extra_likers})
        stamps = sorted((self.created_ts - r.randint(1, 120) * DAY - r.randint(0, DAY) for _ in range(count)),
                        reverse=True)
        for index, taken_at in enumerate(stamps):
            likers = [pk for pk, w in weights.items() if w and r.random() < w]
            r.shuffle(likers)
            comments = []
            for pk in likers:
                if r.random() < (0.35 if weights[pk] > 0.45 else 0.06):
                    comments.append((pk, r.choice(COMMENTS), taken_at + r.randint(60, 3 * DAY)))
            if comments and r.random() < 0.4:
                comments.append((owner, r.choice(OWNER_REPLIES), taken_at + r.randint(3 * DAY, 4 * DAY)))
            caption = r.choice(CAPTIONS).format(city=r.choice(CITIES))
            media_type = r.choices((1, 8, 2), weights=(7, 2, 1))[0]
            self._add_post(owner, r, taken_at=taken_at, caption=caption, media_type=media_type, likers=likers,
                           comments=sorted(comments, key=lambda c: c[2], reverse=True),
                           likes_hidden=index == hidden_index)

    # ------------------------------------------------------------------ #
    # Public world API
    # ------------------------------------------------------------------ #
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def session(self) -> Session:
        """A demo Session for me, with the cookies this world currently accepts."""
        with self._lock:
            now = util.now_iso()
            return Session(cookies=self._cookies(), user_agent=USER_AGENT, user_pk=self.me_pk,
                           username=self._accounts[self.me_pk].username, created_at=now, updated_at=now, demo=True)

    def client(self, pacer: Pacer | None = None) -> "ig.IGClient":
        """Convenience: an IGClient on this world (instant pacer by default)."""
        return ig.IGClient(self.session(), pacer=pacer or Pacer.instant(), transport=self.transport())

    def add_account(self, username: str, *, full_name: str = "", is_private: bool = False,
                    is_verified: bool = False) -> str:
        with self._lock:
            name = util.normalize_username(username)
            if not ig.USERNAME_RE.fullmatch(name) or name in self._usernames:
                raise ValueError(f"pseudo invalide ou déjà pris : {username!r}")
            pk = self._create(self._new_pk(self._rng), name, full_name=full_name, is_private=is_private,
                              is_verified=is_verified).pk
            self._materialized.add(pk)
            return pk

    def follow(self, follower_pk: str, followee_pk: str) -> None:
        """follower starts following followee (shown first in both lists)."""
        with self._lock:
            follower, followee = self._require(follower_pk).pk, self._require(followee_pk).pk
            if follower == followee:
                raise ValueError("un compte ne peut pas se suivre lui-même")
            if follower in self._followers.get(followee, {}):
                return
            self._link(follower, followee, self._tick())
            if follower == self.me_pk:
                self._pending.pop(followee, None)

    def unfollow(self, follower_pk: str, followee_pk: str) -> None:
        with self._lock:
            follower, followee = self._require(follower_pk).pk, self._require(followee_pk).pk
            if self._unlink(follower, followee) and follower == self.me_pk:
                self._unfollowed_by_me.append((self._accounts[followee].username, self._tick()))

    def rename(self, pk: str, new_username: str) -> None:
        with self._lock:
            account = self._require(pk)
            name = util.normalize_username(new_username)
            if not ig.USERNAME_RE.fullmatch(name):
                raise ValueError(f"pseudo invalide : {new_username!r}")
            if self._usernames.get(name, account.pk) != account.pk:
                raise ValueError(f"pseudo déjà pris : {name}")
            self._usernames.pop(account.username, None)
            account.username = name
            self._usernames[name] = account.pk

    def deactivate(self, pk: str) -> None:
        """The account disappears from every list; lookups answer "not found"."""
        with self._lock:
            account = self._require(pk)
            if account.pk == self.me_pk:
                raise ValueError("le compte de démonstration ne peut pas être désactivé")
            account.active = False

    def reactivate(self, pk: str) -> None:
        with self._lock:
            self._require(pk).active = True

    def inject_error(self, kind: str, *, after_requests: int = 0, times: int = 1) -> None:
        """'rate_limited' | 'login_required' | 'checkpoint' (any API request) or 'truncate' (a
        followers/following page answered without next_max_id). Triggers after `after_requests`
        matching requests, `times` times."""
        if kind not in ERROR_KINDS:
            raise ValueError(f"unknown error kind: {kind}")
        with self._lock:
            self._injections.append(_Injection(kind, max(0, int(after_requests)), max(1, int(times))))

    def build_export_zip(self, *, include_pending: bool = True, legacy_format: bool = False) -> bytes:
        """An official-export-like ZIP for me (format written by export_import.write_export_zip)."""
        from . import export_import    # lazy: owned by another module

        with self._lock:
            me = self.me_pk
            followers = [(self._accounts[pk].username, ts) for pk, ts in reversed(self._followers.get(me, {}).items())
                         if self._accounts[pk].active]
            following = [(self._accounts[pk].username, ts) for pk, ts in reversed(self._following.get(me, {}).items())
                         if self._accounts[pk].active]
            pending = [(self._accounts[pk].username, ts) for pk, ts in sorted(self._pending.items(),
                                                                              key=lambda item: -item[1])
                       if self._accounts[pk].active] if include_pending else []
            unfollowed = sorted(self._unfollowed_by_me, key=lambda item: -item[1])
            owner = self._accounts[me].username
        return export_import.write_export_zip(owner_username=owner, followers=followers, following=following,
                                              pending_sent=pending, recently_unfollowed=unfollowed,
                                              legacy_format=legacy_format)

    # -- inspection & test helpers ----------------------------------------
    def account(self, pk: str) -> FakeAccount | None:
        return self._accounts.get(str(pk))

    def pk_of(self, username: str) -> str | None:
        return self._usernames.get(util.normalize_username(username))

    def followers_of(self, pk: str) -> list[str]:
        """Active followers of pk, newest first (Instagram's order)."""
        with self._lock:
            self._materialize(str(pk))
            return [f for f in reversed(self._followers.get(str(pk), {})) if self._accounts[f].active]

    def following_of(self, pk: str) -> list[str]:
        with self._lock:
            self._materialize(str(pk))
            return [g for g in reversed(self._following.get(str(pk), {})) if self._accounts[g].active]

    def posts_of(self, pk: str) -> list[FakePost]:
        """Posts of pk, newest first."""
        return [self._posts[p] for p in self._posts_by_owner.get(str(pk), [])]

    def add_post(self, owner_pk: str, *, caption: str = "", media_type: int = 1, taken_at: int | None = None,
                 likers: Iterable[str] = (), comments: Iterable[tuple[str, str]] = (),
                 likes_hidden: bool = False) -> str:
        """Add a post (likers most recent first, comments as (author pk, text)); returns its media pk."""
        with self._lock:
            owner = self._require(owner_pk).pk
            taken = int(taken_at if taken_at is not None else self._tick())
            notes = [(str(pk), text, taken + 60 * (i + 1)) for i, (pk, text) in enumerate(comments)]
            post = self._add_post(owner, self._rng, taken_at=taken, caption=caption, media_type=media_type,
                                  likers=[str(pk) for pk in likers], comments=sorted(notes, key=lambda c: -c[2]),
                                  likes_hidden=likes_hidden)
            return post.pk

    def rotate_csrftoken(self) -> str:
        """The next answer refreshes the csrftoken cookie (Set-Cookie). Returns the new value."""
        with self._lock:
            self._csrftoken = _token(self._rng, 32)
            self._pending_set_cookies.append(
                f"csrftoken={self._csrftoken}; Domain=.instagram.com; Max-Age=31449600; Path=/; Secure")
            return self._csrftoken

    def expire_session(self) -> None:
        """Invalidate the current session: the next answer deletes the sessionid cookie."""
        with self._lock:
            self._sessionid = self._new_sessionid(self._rng)
            self._pending_set_cookies.append(
                'sessionid=""; Domain=.instagram.com; expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; '
                "Path=/; Secure; HttpOnly")

    # ------------------------------------------------------------------ #
    # Daily simulation
    # ------------------------------------------------------------------ #
    def advance_day(self, rng: random.Random | None = None) -> dict:
        """One day of realistic changes around me and the watched candidates. Returns what happened."""
        with self._lock:
            r = rng or self._rng
            self.day += 1
            me = self.me_pk
            out: dict[str, Any] = {"day": self.day, "followers_gained": [], "followers_lost": [],
                                   "following_added": [], "following_removed": [], "follow_unfollow": [],
                                   "renamed": [], "deactivated": [], "reactivated": [], "watched": {}}
            self._run_planned_unfollows(out)
            self._run_cyclers(r, out)
            for _ in range(r.randint(0, 6)):
                self._gain_follower(r, me, out)
            for _ in range(r.randint(0, 3)):
                pk = self._removable(r, self._followers.get(me, {}))
                if pk:
                    self.unfollow(pk, me)
                    out["followers_lost"].append(self._accounts[pk].username)
            if r.random() < 0.35:
                for _ in range(r.randint(1, 2)):
                    pk = self._newcomer(r, me, as_followee=True)
                    if pk:
                        self.follow(me, pk)
                        out["following_added"].append(self._accounts[pk].username)
            if r.random() < 0.25:
                pk = self._removable(r, self._following.get(me, {}))
                if pk:
                    self.unfollow(me, pk)
                    out["following_removed"].append(self._accounts[pk].username)
            if r.random() < 0.4:                       # follows me now, unfollows in 1-5 days
                pk = self._gain_follower(r, me, out)
                if pk:
                    self._planned_unfollows.append((self.day + r.randint(1, 5), pk, me))
                    out["follow_unfollow"].append(self._accounts[pk].username)
            for pk in self._watched:
                self._evolve_watched(r, pk, out)
            if r.random() < 0.10:
                self._random_rename(r, out)
            if r.random() < 1 / 15:
                pk = self._removable(r, self._followers.get(me, {}))
                if pk:
                    self.deactivate(pk)
                    out["deactivated"].append(self._accounts[pk].username)
            inactive = [pk for pk, a in self._accounts.items() if not a.active]
            if inactive and r.random() < 0.05:
                pk = r.choice(inactive)
                self.reactivate(pk)
                out["reactivated"].append(self._accounts[pk].username)
            return out

    def _run_planned_unfollows(self, out: dict) -> None:
        due = [item for item in self._planned_unfollows if item[0] <= self.day]
        self._planned_unfollows = [item for item in self._planned_unfollows if item[0] > self.day]
        for _, follower, followee in due:
            if follower in self._followers.get(followee, {}):
                self.unfollow(follower, followee)
                if followee == self.me_pk:
                    out["followers_lost"].append(self._accounts[follower].username)

    def _run_cyclers(self, r: random.Random, out: dict) -> None:
        me = self.me_pk
        for pk, next_day in sorted(self._cyclers.items()):
            if next_day > self.day or not self._accounts[pk].active or pk in self._followers.get(me, {}):
                continue
            self.follow(pk, me)
            self._planned_unfollows.append((self.day + r.randint(1, 4), pk, me))
            self._cyclers[pk] = self.day + r.randint(7, 12)
            out["followers_gained"].append(self._accounts[pk].username)
            out["follow_unfollow"].append(self._accounts[pk].username)

    def _gain_follower(self, r: random.Random, target: str, out: dict) -> str | None:
        pk = self._newcomer(r, target)
        if pk:
            self.follow(pk, target)
            if target == self.me_pk:
                out["followers_gained"].append(self._accounts[pk].username)
        return pk

    def _evolve_watched(self, r: random.Random, target: str, out: dict) -> None:
        stats = {"followers_gained": 0, "followers_lost": 0, "following_added": 0, "following_removed": 0}
        for _ in range(r.randint(0, 4)):
            if self._gain_follower(r, target, out):
                stats["followers_gained"] += 1
        for _ in range(r.randint(0, 2)):
            pk = self._removable(r, self._followers.get(target, {}))
            if pk:
                self.unfollow(pk, target)
                stats["followers_lost"] += 1
        if r.random() < 0.15:
            pk = self._newcomer(r, target, as_followee=True)
            if pk:
                self.follow(target, pk)
                stats["following_added"] += 1
        if r.random() < 0.10:
            pk = self._removable(r, self._following.get(target, {}))
            if pk:
                self.unfollow(target, pk)
                stats["following_removed"] += 1
        out["watched"][self._accounts[target].username] = stats

    def _random_rename(self, r: random.Random, out: dict) -> None:
        me = self.me_pk
        pool = sorted(set(self._followers.get(me, {})) | set(self._following.get(me, {})))
        pool = [pk for pk in pool if pk not in self._watched and self._accounts[pk].active]
        if not pool:
            return
        account = self._accounts[r.choice(pool)]
        old = account.username
        base = old.strip("._")[:24]
        candidates = [f"{base}_", f"{base}.off", f"_{base}", f"{base}{r.randint(1, 99)}", f"the.{base}",
                      f"{base}.pro", base.replace(".", "_") if "." in base else f"{base}.x"]
        for candidate in [c for c in candidates if ig.USERNAME_RE.fullmatch(c) and c not in self._usernames]:
            self.rename(account.pk, candidate)
            out["renamed"].append({"pk": account.pk, "old": old, "new": candidate})
            return

    def _newcomer(self, r: random.Random, target: str, *, as_followee: bool = False) -> str | None:
        """An active account not yet linked to target (25 % of the time a brand-new account)."""
        linked = self._following.get(target, {}) if as_followee else self._followers.get(target, {})
        excluded = {target, self.me_pk, *self._watched, *self._cyclers}
        candidates = [pk for pk in self._accounts if pk not in excluded]
        if not candidates or r.random() < 0.25:
            pk = self._create_person(r)
            return pk if pk not in linked else None
        for _ in range(30):
            pk = r.choice(candidates)
            if pk not in linked and self._accounts[pk].active:
                return pk
        return None

    def _removable(self, r: random.Random, relations: dict[str, int]) -> str | None:
        protected = {self.me_pk, *self._watched, *self._cyclers}
        planned = {f for _, f, _ in self._planned_unfollows}
        pool = [pk for pk in relations if pk not in protected and pk not in planned and self._accounts[pk].active]
        return r.choice(pool) if pool else None

    # ------------------------------------------------------------------ #
    # Internals: accounts, relationships, posts
    # ------------------------------------------------------------------ #
    def _create(self, pk: str, username: str, *, full_name: str = "", is_private: bool = False,
                is_verified: bool = False, biography: str = "") -> FakeAccount:
        account = FakeAccount(pk=pk, username=username, full_name=full_name, is_private=is_private,
                              is_verified=is_verified, biography=biography)
        self._accounts[pk] = account
        self._usernames[username] = pk
        return account

    def _new_pk(self, r: random.Random) -> str:
        while True:
            digits = r.choice((8, 9, 10, 10, 11, 11, 11))
            pk = str(r.randrange(10 ** (digits - 1), 10 ** digits))
            if pk not in self._accounts:
                return pk

    def _free_username(self, base: str, r: random.Random) -> str:
        base = re.sub(r"[^a-z0-9._]", "", base.lower())[:26] or "compte"
        name = base
        while name in self._usernames or not ig.USERNAME_RE.fullmatch(name):
            name = f"{base}{r.choice(['', '_', '.'])}{r.randint(1, 999)}"[:30]
        return name

    def _require(self, pk: str) -> FakeAccount:
        account = self._accounts.get(str(pk))
        if account is None:
            raise KeyError(f"unknown account: {pk}")
        return account

    def _tick(self) -> int:
        """Current simulated time (util clock), strictly increasing between relationship changes."""
        ts = max(int(util.utcnow().timestamp()), self._last_tick + 1)
        self._last_tick = ts
        return ts

    def _link(self, follower: str, followee: str, ts: int) -> None:
        self._followers.setdefault(followee, {}).pop(follower, None)
        self._followers[followee][follower] = ts
        self._following.setdefault(follower, {}).pop(followee, None)
        self._following[follower][followee] = ts

    def _unlink(self, follower: str, followee: str) -> bool:
        removed = self._followers.get(followee, {}).pop(follower, None) is not None
        self._following.get(follower, {}).pop(followee, None)
        return removed

    def _insert_history(self, edges: Iterable[tuple[str, str]], r: random.Random) -> None:
        """Old relationships (60 days to 3 years before the world was created), in time order."""
        touched: set[str] = set()
        dated = []
        for follower, followee in edges:
            if follower not in self._followers.get(followee, {}):
                dated.append((self.created_ts - r.randint(60 * DAY, 3 * YEAR), follower, followee))
        for ts, follower, followee in sorted(dated):
            self._link(follower, followee, ts)
            touched.update((follower, followee))
        for pk in touched:      # older history may arrive after newer links: keep time order
            for table in (self._followers, self._following):
                if pk in table:
                    table[pk] = dict(sorted(table[pk].items(), key=lambda item: item[1]))

    def _materialize(self, pk: str) -> None:
        """Give an account of the background crowd its own followers/following, once."""
        if pk in self._materialized or pk not in self._accounts:
            return
        self._materialized.add(pk)
        r = random.Random(f"{self.seed}:materialize:{pk}")
        pool = [p for p in self._accounts if p not in self._materialized]
        if not pool:
            return
        edges = [(f, pk) for f in r.sample(pool, min(len(pool), r.randint(15, 420)))]
        edges += [(pk, g) for g in r.sample(pool, min(len(pool), r.randint(15, 380)))]
        self._insert_history(edges, r)

    def _add_post(self, owner: str, r: random.Random, *, taken_at: int, caption: str, media_type: int,
                  likers: list[str], comments: list[tuple[str, str, int]], likes_hidden: bool) -> FakePost:
        while True:
            pk = str(3_000_000_000_000_000_000 + r.randrange(10 ** 18))
            if pk not in self._posts:
                break
        post = FakePost(pk=pk, owner_pk=owner, taken_at=taken_at, caption=caption, media_type=media_type,
                        likers=likers, comments=comments, likes_hidden=likes_hidden)
        self._posts[pk] = post
        posts = self._posts_by_owner.setdefault(owner, [])
        posts.append(pk)
        posts.sort(key=lambda p: self._posts[p].taken_at, reverse=True)
        return post

    def _can_view(self, pk: str) -> bool:
        account = self._accounts[pk]
        return pk == self.me_pk or not account.is_private or self.me_pk in self._followers.get(pk, {})

    def _active(self, pk: str) -> FakeAccount | None:
        account = self._accounts.get(str(pk))
        return account if account is not None and account.active else None

    def _search(self, query: str) -> list[FakeAccount]:
        if not query:
            return []
        exact = self._active(self._usernames.get(query, ""))
        found = [exact] if exact else []
        prefix = sorted((a for a in self._accounts.values()
                         if a.active and a is not exact and a.username.startswith(query)),
                        key=lambda a: (len(a.username), a.username))
        contains = sorted((a for a in self._accounts.values()
                           if a.active and a is not exact and query in a.username and not a.username.startswith(query)),
                          key=lambda a: (len(a.username), a.username))
        return (found + prefix + contains)[:10]

    def _cookies(self) -> list[dict]:
        expires = float(int(util.utcnow().timestamp()) + YEAR)

        def cookie(name: str, value: str, *, http_only: bool = True, same_site: str = "None") -> dict:
            return {"name": name, "value": value, "domain": ".instagram.com", "path": "/", "expires": expires,
                    "httpOnly": http_only, "secure": True, "sameSite": same_site}

        rur = f'"CCO\\054{self.me_pk}\\054{int(expires)}:01f{self._csrftoken[:20]}"'
        return [cookie("sessionid", self._sessionid), cookie("ds_user_id", self.me_pk, http_only=False),
                cookie("csrftoken", self._csrftoken, http_only=False, same_site="Lax"), cookie("mid", self._mid),
                cookie("ig_did", self._ig_did), cookie("datr", self._datr), cookie("rur", rur, same_site="Lax")]

    def _new_sessionid(self, r: random.Random) -> str:
        return f"{ME_PK}%3A{_token(r, 14)}%3A{r.randint(1, 28)}%3AAY{_token(r, 40)}"

    def _take_injection(self, list_request: bool) -> str | None:
        triggered: _Injection | None = None
        for injection in self._injections:
            if injection.kind == "truncate" and not list_request:
                continue
            if injection.skip > 0:
                injection.skip -= 1
            elif triggered is None:
                triggered = injection
        if triggered is None:
            return None
        triggered.times -= 1
        if triggered.times <= 0:
            self._injections.remove(triggered)
        return triggered.kind

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    def _handle(self, request: httpx.Request) -> httpx.Response:
        with self._lock:
            self.request_count += 1
            self.request_log.append((request.method, request.url.path))
            response = self._dispatch(request)
            if self._pending_set_cookies:
                headers = list(response.headers.multi_items())
                headers += [("set-cookie", value) for value in self._pending_set_cookies]
                self._pending_set_cookies.clear()
                response = httpx.Response(response.status_code, headers=headers, content=response.content)
            return response

    def _dispatch(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host != "www.instagram.com":
            return _html(404, APP_SHELL_404)
        cookies = _parse_cookies(request.headers.get("cookie", ""))
        logged_in = cookies.get("sessionid") == self._sessionid
        if path == ig.HOME_PATH and request.method == "GET":
            return self._home(logged_in)
        profile_page = re.fullmatch(r"/([a-z0-9._]{1,30})/", path)
        if profile_page and request.method == "GET" and not path.startswith(("/api/", "/graphql/", "/web/")):
            if not logged_in:
                return _redirect(f"{ig.BASE_URL}/accounts/login/?next={quote(path)}")
            if "profile_page" in self.retired:      # route gone: answered as an error, not as "page introuvable"
                return _html(400, APP_SHELL_404)
            return self._profile_page(profile_page.group(1))
        if path == ig.ROUTE_DEFINITIONS_PATH and request.method == "POST":
            if not logged_in:
                return _redirect(f"{ig.BASE_URL}/accounts/login/?next={quote(path)}")
            if "route_definitions" in self.retired:
                return _html(404, APP_SHELL_404)
            return self._route_definitions(request)
        if not path.startswith(("/api/", "/graphql/", "/web/")):
            return _html(404, APP_SHELL_404)
        if request.headers.get("x-ig-app-id") != ig.IG_APP_ID:
            return _json(400, {"message": "useragent mismatch", "status": "fail"})
        if not logged_in:
            return _redirect(f"{ig.BASE_URL}/accounts/login/?next={quote(path)}")
        if request.method == "POST" and request.headers.get("x-csrftoken") != cookies.get("csrftoken"):
            return _html(403, CSRF_403)
        self.received_claims.append(request.headers.get("x-ig-www-claim", ""))
        name, params = self._route(request)
        if name is None:
            return _html(404, APP_SHELL_404)
        injected = self._take_injection(list_request=name in _LIST_ROUTES)
        if injected in ("rate_limited", "login_required", "checkpoint"):
            return self._injected(injected, path)
        if name in self.retired:
            return _html(404, APP_SHELL_404)
        response = getattr(self, f"_api_{name}")(request, params, truncate=injected == "truncate")
        if response.status_code == 200:
            response.headers["x-ig-set-www-claim"] = self._www_claim
        return response

    @staticmethod
    def _route(request: httpx.Request) -> tuple[str | None, dict]:
        for name, method, regex in _ROUTES:
            match = regex.match(request.url.path)
            if match and request.method == method:
                return name, match.groupdict()
        return None, {}

    def _injected(self, kind: str, path: str) -> httpx.Response:
        if kind == "rate_limited":
            headers = {"retry-after": str(self.retry_after)} if self.retry_after else None
            return _json(429, {"message": "Please wait a few minutes before you try again.", "require_login": True,
                               "status": "fail"}, headers)
        if kind == "login_required":
            return _redirect(f"{ig.BASE_URL}/accounts/login/?next={quote(path)}")
        return _json(400, {"message": "checkpoint_required",
                           "checkpoint_url": f"{ig.BASE_URL}/challenge/?next={quote(path)}",
                           "lock": False, "flow_render_type": 0, "status": "fail"})

    def _home(self, logged_in: bool) -> httpx.Response:
        handlers = [["LSD", [], {"token": self._lsd}, 323]]
        extra = ""
        if logged_in:
            handlers.insert(0, ["DTSGInitialData", [], {"token": self._fb_dtsg, "async_get_token": "Ab"}, 258])
            extra = (f'<script>requireLazy(["CurrentUserInitialData"],function(){{}});'
                     f'"IG_USER_EIMU":"{self._eimu}"</script>')
        data = {"require": [["ScheduledServerJS", "handle", None, [{"__bbox": {"define": handlers}}]]]}
        page = ('<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><title>Instagram</title></head><body>'
                f'<script type="application/json" data-sjs>{json.dumps(data, separators=(",", ":"))}</script>{extra}'
                "</body></html>")
        return _html(200, page)

    # -- Username -> id (route definitions, profile page) ----------------------
    def _visible_pk(self, username: str) -> str | None:
        pk = self._usernames.get(util.normalize_username(username))
        return pk if pk and self._active(pk) is not None else None

    def _route_definitions(self, request: httpx.Request) -> httpx.Response:
        form = dict(parse_qsl(request.content.decode("utf-8"), keep_blank_values=True))
        if (form.get("fb_dtsg") != self._fb_dtsg or form.get("lsd") != self._lsd
                or request.headers.get("x-fb-lsd") != self._lsd):
            return _js_guarded({"__ar": 1, "error": 1357004, "errorSummary": "Sorry, something went wrong",
                                "payload": None, "lid": _token(self._rng, 19)})
        route = form.get("route_urls[0]", "")
        match = re.fullmatch(r"/([a-z0-9._]{1,30})/", route)
        pk = self._visible_pk(match.group(1)) if match else None
        if pk is None:
            result = {"type": "route_definition", "redirect_result": None,
                      "exports": {"rootView": {"resource": "PolarisErrorRoot", "props": {"page_id": "httpErrorPage"}}}}
        else:
            result = {"type": "route_definition",
                      "exports": {"rootView": {"resource": "PolarisProfilePageContentQuery",
                                               "props": {"page_id": f"profilePage_{pk}", "profile_id": pk,
                                                         "polaris_preload": {"id": pk}}}}}
        return _js_guarded({"__ar": 1, "payload": {"payloads": {route: {"error": False, "result": result}}},
                            "lid": _token(self._rng, 19)})

    def _profile_page(self, username: str) -> httpx.Response:
        pk = self._visible_pk(username)
        if pk is None:
            return _html(404, APP_SHELL_404)
        props = json.dumps({"page_id": f"profilePage_{pk}", "profile_id": pk}, separators=(",", ":"))
        page = ('<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><title>Instagram</title>'
                f'<meta property="al:ios:url" content="instagram://user?username={username}"></head><body>'
                f'<script type="application/json" data-sjs>{{"props":{props}}}</script></body></html>')
        return _html(200, page)

    # -- REST endpoints ------------------------------------------------------
    def _api_followers(self, request: httpx.Request, params: dict, *, truncate: bool = False) -> httpx.Response:
        return self._friendships(request, params["user_id"], "followers", truncate)

    def _api_following(self, request: httpx.Request, params: dict, *, truncate: bool = False) -> httpx.Response:
        return self._friendships(request, params["user_id"], "following", truncate)

    def _friendships(self, request: httpx.Request, pk: str, which: str, truncate: bool) -> httpx.Response:
        account = self._active(pk)
        if account is None:
            return _json(400, {"message": f"unable to fetch {which}", "status": "fail"})
        if not self._can_view(pk):
            return _json(400, {"message": "Not authorized to view user", "status": "fail"})
        items = self.followers_of(pk) if which == "followers" else self.following_of(pk)
        query = request.url.params
        search = (query.get("query") or "").strip().casefold()
        if search:      # Instagram's search inside the list: one page of matches, no pagination
            matches = [p for p in items if self._list_search_match(self._accounts[p], search)][:self.page_size]
            return _json(200, {"users": [self._user_json(self._accounts[p]) for p in matches], "big_list": False,
                               "page_size": len(matches), "has_more": False, "status": "ok"})
        if self.unstable_lists and pk != self.me_pk:
            items = self._reranked(items)
        count = max(1, min(_int(query.get("count"), 12), self.page_size))
        offset = self._decode_list_cursor(query.get("max_id"), which)
        if offset is None:
            return _json(400, {"message": "Invalid max_id", "status": "fail"})
        page = items[offset:offset + count]
        end = offset + len(page)
        more = end < len(items) and not truncate
        body: dict[str, Any] = {"users": [self._user_json(self._accounts[p]) for p in page], "big_list": more,
                                "page_size": count, "has_more": more, "should_limit_list_of_followers": False,
                                "use_clickable_see_more": False, "show_spam_follow_request_tab": False,
                                "status": "ok"}
        if more:
            body["next_max_id"] = _b64({"o": end, "l": which[:3]}) if which == "followers" else str(end)
        return _json(200, body)

    @staticmethod
    def _list_search_match(account: FakeAccount, search: str) -> bool:
        return search in account.username.casefold() or any(
            word.casefold().startswith(search) for word in (account.full_name or "").split())

    def _reranked(self, items: list[str]) -> list[str]:
        """A fresh, slightly different ranking of the list, like Instagram for every page request."""
        jitter = self.unstable_jitter
        noisy = [(i + self._rng.uniform(-jitter, jitter), p) for i, p in enumerate(items)]
        return [p for _, p in sorted(noisy)]

    @staticmethod
    def _decode_list_cursor(token: str | None, which: str) -> int | None:
        if not token:
            return 0
        if which == "following":
            return int(token) if token.isdigit() else None
        data = _unb64(token)
        offset = data.get("o") if data else None
        return offset if isinstance(offset, int) and offset >= 0 and data.get("l") == which[:3] else None

    def _api_user_info(self, request: httpx.Request, params: dict, **_) -> httpx.Response:
        account = self._active(params["user_id"])
        if account is None:
            return _json(404, {"message": "User not found", "status": "fail"})
        return _json(200, {"user": self._user_info_json(account), "status": "ok"})

    def _api_topsearch(self, request: httpx.Request, params: dict, **_) -> httpx.Response:
        query = util.normalize_username(request.url.params.get("query", ""))
        users = [{"position": i, "user": self._search_json(a)} for i, a in enumerate(self._search(query))]
        return _json(200, {"users": users, "places": [], "hashtags": [], "has_more": False,
                           "rank_token": _token(self._rng, 12), "clear_client_cache": False, "status": "ok"})

    def _api_feed(self, request: httpx.Request, params: dict, **_) -> httpx.Response:
        account = self._active(params["user_id"])
        if account is None:
            return _json(404, {"message": "User not found", "status": "fail"})
        if not self._can_view(account.pk):
            return _json(400, {"message": "Not authorized to view user", "status": "fail"})
        posts = self.posts_of(account.pk)
        query = request.url.params
        count = max(1, min(_int(query.get("count"), 12), 33))
        start = 0
        if query.get("max_id"):
            ids = [p.media_id for p in posts]
            if query["max_id"] not in ids:
                return _json(400, {"message": "Invalid max_id", "status": "fail"})
            start = ids.index(query["max_id"]) + 1
        page = posts[start:start + count]
        more = start + len(page) < len(posts)
        body: dict[str, Any] = {"items": [self._media_json(p) for p in page], "num_results": len(page),
                                "more_available": more, "auto_load_more_enabled": True, "status": "ok"}
        if more:
            body["next_max_id"] = page[-1].media_id
        return _json(200, body)

    def _api_likers(self, request: httpx.Request, params: dict, **_) -> httpx.Response:
        post, error = self._visible_post(params["media_id"])
        if error is not None:
            return error
        users = [self._user_json(self._accounts[pk]) for pk in post.likers if self._active(pk)]
        return _json(200, {"users": users, "user_count": len(users), "status": "ok"})

    def _api_comments(self, request: httpx.Request, params: dict, **_) -> httpx.Response:
        post, error = self._visible_post(params["media_id"])
        if error is not None:
            return error
        comments = [c for c in post.comments if self._active(c[0])]
        offset = 0
        min_id = request.url.params.get("min_id")
        if min_id:
            data = _json_or_none(min_id)
            cursor = _unb64(str(data.get("server_cursor"))) if isinstance(data, dict) else None
            offset = cursor.get("c") if cursor else None
            if not isinstance(offset, int):
                return _json(400, {"message": "Invalid min_id", "status": "fail"})
        page = comments[offset:offset + self.comment_page_size]
        more = offset + len(page) < len(comments)
        body: dict[str, Any] = {
            "comments": [self._comment_json(post, offset + i, c) for i, c in enumerate(page)],
            "comment_count": len(comments), "caption": None, "caption_is_edited": False,
            "has_more_comments": False, "has_more_headload_comments": more,
            "media_header_display": "none", "can_view_more_preview_comments": False, "status": "ok"}
        if more:
            body["next_min_id"] = json.dumps({"server_cursor": _b64({"c": offset + len(page)}),
                                              "is_server_cursor_inverse": True}, separators=(",", ":"))
        return _json(200, body)

    def _visible_post(self, media_pk: str) -> tuple[FakePost | None, httpx.Response | None]:
        post = self._posts.get(media_pk)
        if post is None or not self._accounts[post.owner_pk].active:
            return None, _json(400, {"message": "Media not found or unavailable", "status": "fail"})
        if not self._can_view(post.owner_pk):
            return None, _json(400, {"message": "Not authorized to view user", "status": "fail"})
        return post, None

    # -- GraphQL -------------------------------------------------------------
    def _api_web_form_data(self, request: httpx.Request, params: dict, **_) -> httpx.Response:
        me = self._accounts[self.me_pk]
        return _json(200, {"form_data": {"first_name": me.full_name, "email": "demo@example.invalid",
                                         "username": me.username, "phone_number": "", "biography": "",
                                         "external_url": "", "chaining_enabled": True}, "status": "ok"})

    def _api_graphql_query(self, request: httpx.Request, params: dict, **_) -> httpx.Response:
        form = dict(parse_qsl(request.content.decode("utf-8"), keep_blank_values=True))
        if (form.get("fb_dtsg") != self._fb_dtsg or form.get("lsd") != self._lsd
                or request.headers.get("x-fb-lsd") != self._lsd):
            # Real Instagram (verified 2026-11-09) answers its HTML page without the page tokens.
            return _html(200, APP_SHELL_404)
        query = _QUERY_BY_DOC_ID.get(form.get("doc_id", ""))
        if query is None or query.path != ig.GRAPHQL_QUERY_PATH or self._query_retired(query, form["doc_id"]):
            return _graphql_execution_error()
        variables = _json_or_none(form.get("variables")) or {}
        if query is ig.PROFILE_QUERY:
            account = self._active(str(variables.get("id") or ""))
            user = self._profile_json(account) if account else None
            return _json(200, {"data": {"user": user}, "extensions": {"is_final": True}, "status": "ok"})
        users = [self._search_json(a) for a in self._search(util.normalize_username(str(variables.get("query") or "")))]
        result = {"users": users, "rank_token": _token(self._rng, 16), "has_more": False}
        return _json(200, {"data": {query.root: result}, "extensions": {"is_final": True}, "status": "ok"})

    def _api_graphql_web(self, request: httpx.Request, params: dict, **_) -> httpx.Response:
        form = dict(parse_qsl(request.content.decode("utf-8"), keep_blank_values=True))
        if (form.get("fb_dtsg") != self._fb_dtsg or form.get("lsd") != self._lsd
                or request.headers.get("x-fb-lsd") != self._lsd):
            return _js_guarded({"__ar": 1, "error": 1357004, "errorSummary": "Sorry, something went wrong",
                                "errorDescription": "Please try closing and re-opening your browser window.",
                                "payload": None, "bootloadable": {}, "ixData": {}, "lid": _token(self._rng, 19)})
        query = _QUERY_BY_DOC_ID.get(form.get("doc_id", ""))
        if query is not ig.POSTS_QUERY or self._query_retired(query, form["doc_id"]):
            return _graphql_execution_error()
        variables = _json_or_none(form.get("variables")) or {}
        account = self._active(self._usernames.get(util.normalize_username(str(variables.get("username") or "")), ""))
        if account is None:
            return _graphql_object_error(query.root, "User not found")
        if not self._can_view(account.pk):
            return _graphql_object_error(query.root, "Not authorized to view user")
        posts = self.posts_of(account.pk)
        first = max(1, min(_int(variables.get("first"), 12), 50))
        offset = 0
        if variables.get("after"):
            cursor = _unb64(str(variables["after"]))
            offset = cursor.get("p") if cursor else None
            if not isinstance(offset, int):
                return _graphql_object_error(query.root, "Invalid cursor")
        page = posts[offset:offset + first]
        end = offset + len(page)
        more = end < len(posts)
        connection = {
            "edges": [{"node": self._media_json(p), "cursor": _b64({"p": offset + i + 1})} for i, p in enumerate(page)],
            "page_info": {"end_cursor": _b64({"p": end}) if more else None, "has_next_page": more,
                          "has_previous_page": offset > 0, "start_cursor": None},
        }
        return _json(200, {"data": {query.root: connection}, "extensions": {"is_final": True}})

    def _query_retired(self, query: ig.GraphQLQuery, doc_id: str) -> bool:
        return f"graphql:{query.key}" in self.retired or doc_id in self.retired

    # -- JSON shapes -----------------------------------------------------------
    def _user_json(self, a: FakeAccount) -> dict:
        return {"pk": a.pk, "pk_id": a.pk, "id": a.pk, "strong_id__": a.pk, "username": a.username,
                "full_name": a.full_name, "is_private": a.is_private, "is_verified": a.is_verified,
                "profile_pic_id": f"{3_100_000_000_000_000_000 + int(a.pk)}_{a.pk}",
                "profile_pic_url": a.profile_pic_url, "has_anonymous_profile_picture": False,
                "fbid_v2": _fbid(a.pk), "third_party_downloads_enabled": 0, "account_badges": [],
                "latest_reel_media": 0, "is_favorite": False}

    def _friendship(self, a: FakeAccount) -> dict | None:
        if a.pk == self.me_pk:
            return None
        me = self.me_pk
        return {"following": me in self._followers.get(a.pk, {}), "followed_by": a.pk in self._followers.get(me, {}),
                "blocking": False, "muting": False, "is_private": a.is_private, "incoming_request": False,
                "outgoing_request": a.pk in self._pending, "is_bestie": False, "is_restricted": False,
                "is_feed_favorite": False, "is_eligible_to_subscribe": False}

    def _profile_json(self, a: FakeAccount) -> dict:
        """PolarisProfilePageContentQuery shape ("id" is a Facebook-style id, not the pk)."""
        return {"pk": a.pk, "id": _fbid(a.pk), "username": a.username, "full_name": a.full_name,
                "is_private": a.is_private, "is_verified": a.is_verified, "profile_pic_url": a.profile_pic_url,
                "hd_profile_pic_url_info": {"url": a.profile_pic_url.replace("s150x150", "s320x320")},
                "biography": a.biography, "follower_count": len(self.followers_of(a.pk)),
                "following_count": len(self.following_of(a.pk)), "media_count": len(self.posts_of(a.pk)),
                "friendship_status": self._friendship(a), "account_type": 3 if a.is_verified else 1,
                "is_business": a.is_verified, "category": None, "external_url": None, "bio_links": [],
                "is_embeds_disabled": False, "show_account_transparency_details": True}

    def _user_info_json(self, a: FakeAccount) -> dict:
        """/api/v1/users/{pk}/info/ shape (int pk, no relationship flags)."""
        return {"pk": int(a.pk), "pk_id": a.pk, "username": a.username, "full_name": a.full_name,
                "is_private": a.is_private, "is_verified": a.is_verified, "profile_pic_url": a.profile_pic_url,
                "biography": a.biography, "follower_count": len(self.followers_of(a.pk)),
                "following_count": len(self.following_of(a.pk)), "media_count": len(self.posts_of(a.pk)),
                "account_type": 1, "has_anonymous_profile_picture": False}

    def _search_json(self, a: FakeAccount) -> dict:
        return {"pk": a.pk, "id": _fbid(a.pk), "username": a.username, "full_name": a.full_name,
                "is_private": a.is_private, "is_verified": a.is_verified, "profile_pic_url": a.profile_pic_url,
                "search_social_context": None, "friendship_status": self._friendship(a)}

    def _media_json(self, p: FakePost) -> dict:
        owner = self._accounts[p.owner_pk]
        likes = len([pk for pk in p.likers if self._active(pk)])
        url = f"https://scontent.fake.invalid/v/t51.2885-15/{p.pk}"
        candidates = [{"url": f"{url}_1080.jpg", "width": 1080, "height": 1350},
                      {"url": f"{url}_640.jpg", "width": 640, "height": 800},
                      {"url": f"{url}_320.jpg", "width": 320, "height": 400}]
        body: dict[str, Any] = {
            "pk": p.pk, "id": p.media_id, "code": p.code, "taken_at": p.taken_at, "media_type": p.media_type,
            "product_type": {1: "feed", 2: "clips", 8: "carousel_container"}.get(p.media_type, "feed"),
            "like_count": 0 if p.likes_hidden and p.owner_pk != self.me_pk else likes,
            "like_and_view_counts_disabled": p.likes_hidden,
            "comment_count": len([c for c in p.comments if self._active(c[0])]),
            "caption": {"pk": str(int(p.pk) + 1), "text": p.caption, "created_at": p.taken_at} if p.caption else None,
            "image_versions2": {"candidates": candidates},
            "user": {"pk": owner.pk, "username": owner.username, "is_private": owner.is_private},
        }
        if p.media_type == 8:
            body["carousel_media_count"] = 3
            body["carousel_media"] = [{"pk": f"{p.pk}{i}", "media_type": 1,
                                       "image_versions2": {"candidates": candidates}} for i in range(3)]
        return body

    def _comment_json(self, post: FakePost, index: int, comment: tuple[str, str, int]) -> dict:
        author, text, ts = comment
        return {"pk": str(int(post.pk) + 100 + index), "user_id": author, "type": 0, "text": text,
                "created_at": ts, "created_at_utc": ts, "content_type": "comment", "status": "Active",
                "comment_like_count": 0, "child_comment_count": 0, "preview_child_comments": [],
                "user": self._user_json(self._accounts[author])}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _pick(r: random.Random, pool: list[str], k: int, taken: set[str]) -> list[str]:
    """k distinct items of pool not in `taken` (which is updated)."""
    candidates = [p for p in pool if p not in taken]
    chosen = r.sample(candidates, min(k, len(candidates)))
    taken.update(chosen)
    return chosen


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _json_or_none(text: str | None) -> Any:
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def _json(status: int, body: Any, headers: dict | None = None) -> httpx.Response:
    content = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return httpx.Response(status, headers={"content-type": "application/json; charset=utf-8", **(headers or {})},
                          content=content)


def _html(status: int, page: str) -> httpx.Response:
    return httpx.Response(status, headers={"content-type": "text/html; charset=utf-8"}, content=page.encode("utf-8"))


def _redirect(location: str) -> httpx.Response:
    return httpx.Response(302, headers={"location": location, "content-type": "text/html; charset=utf-8"}, content=b"")


def _js_guarded(body: dict) -> httpx.Response:
    content = (ig.JS_GUARD + json.dumps(body, separators=(",", ":"))).encode("utf-8")
    return httpx.Response(200, headers={"content-type": "text/javascript; charset=utf-8"}, content=content)


def _graphql_execution_error() -> httpx.Response:
    """What Instagram answers for an unknown or retired doc_id."""
    return _json(200, {"data": None, "errors": [{"message": "execution error", "severity": "CRITICAL",
                                                 "code": 1675002, "summary": "Query error", "is_silent": False,
                                                 "is_transient": False, "requires_reauth": False}],
                       "extensions": {"is_final": True}, "status": "ok"})


def _graphql_object_error(root: str, message: str) -> httpx.Response:
    return _json(200, {"data": {root: None}, "errors": [{"message": message, "severity": "ERROR", "code": 1675030,
                                                         "is_silent": False, "is_transient": False}],
                       "extensions": {"is_final": True}, "status": "ok"})
