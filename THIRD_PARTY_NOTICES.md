# Third-party notices

- `skill/news-aggregator-skill/` is a modified copy of
  [cclank/news-aggregator-skill](https://github.com/cclank/news-aggregator-skill), MIT License.
  Local modifications are marked with `LOCAL PATCH` comments (notably in `scripts/fetch_news.py`).
  The upstream `README.md`, `SKILL.md`, `templates.md`, `instructions/` and `user_sources.opml.example`
  are kept unmodified.
- `newsnow_hot.py` uses the public NewsNow API (https://newsnow.busiyi.world) and ports the
  `calculate_news_weight` weighting scheme from TrendRadar (https://github.com/sansan0/TrendRadar).
- Data sources queried at runtime: Google News RSS, Google Trends RSS, Hacker News Algolia API,
  Hugging Face Hub API, alphaXiv API, arXiv Atom API / RSS, GitHub Trending & Search API,
  OpenAlex API, NewsNow API, fxtwitter API, x.com guest pages, USGS earthquake feed, and various
  public RSS feeds listed in the source files.
