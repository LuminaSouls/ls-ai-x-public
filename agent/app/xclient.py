"""X (Twitter) via the OFFICIAL API only (no scraping or automation of x.com login).
Get keys at developer.x.com (the free tier allows a limited number of posts per month).
Every post goes through owner approval in the dashboard."""
from .config import X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_SECRET


def _client():
    import tweepy
    if not all([X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_SECRET]):
        raise RuntimeError("X API keys not set in .env (X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_SECRET)")
    return tweepy.Client(consumer_key=X_API_KEY, consumer_secret=X_API_SECRET,
                         access_token=X_ACCESS_TOKEN, access_token_secret=X_ACCESS_SECRET)


def post(text, reply_to=None):
    r = _client().create_tweet(text=text, in_reply_to_tweet_id=reply_to)
    return {"id": r.data["id"], "url": f"https://x.com/i/web/status/{r.data['id']}"}


def delete(tweet_id):
    _client().delete_tweet(tweet_id)
    return {"deleted": tweet_id}
