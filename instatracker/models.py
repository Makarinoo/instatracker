"""Plain data objects exchanged between the Instagram client and the rest of the app."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class UserSummary:
    """One account as it appears in a follower/following/likers list."""

    pk: str
    username: str
    full_name: str = ""
    is_private: bool = False
    is_verified: bool = False
    profile_pic_url: str = ""


@dataclass(frozen=True)
class Profile:
    """A full profile (lookup by username, or the logged-in account)."""

    pk: str
    username: str
    full_name: str = ""
    is_private: bool = False
    is_verified: bool = False
    profile_pic_url: str = ""
    biography: str = ""
    followers_count: int | None = None
    following_count: int | None = None
    media_count: int | None = None
    followed_by_viewer: bool | None = None   # the logged-in user follows this profile
    follows_viewer: bool | None = None       # this profile follows the logged-in user
    requested_by_viewer: bool | None = None  # follow request sent by the logged-in user, pending

    def summary(self) -> UserSummary:
        return UserSummary(
            pk=self.pk,
            username=self.username,
            full_name=self.full_name,
            is_private=self.is_private,
            is_verified=self.is_verified,
            profile_pic_url=self.profile_pic_url,
        )


@dataclass
class UserPage:
    """One page of a follower/following list. next_cursor is None on the last page."""

    users: list[UserSummary] = field(default_factory=list)
    next_cursor: str | None = None


@dataclass(frozen=True)
class MediaItem:
    """One post of a profile."""

    id: str                     # media id as expected by the likers/comments endpoints
    code: str = ""              # shortcode, https://www.instagram.com/p/{code}/
    taken_at: str = ""          # ISO-8601 UTC ('' if unknown)
    media_type: int = 1         # 1 photo, 2 video, 8 carousel
    like_count: int | None = None
    comment_count: int | None = None
    thumbnail_url: str = ""
    caption: str = ""


@dataclass
class MediaPage:
    items: list[MediaItem] = field(default_factory=list)
    next_cursor: str | None = None


@dataclass
class CommentPage:
    """Authors of one page of comments (one entry per comment, may repeat)."""

    authors: list[UserSummary] = field(default_factory=list)
    next_cursor: str | None = None
