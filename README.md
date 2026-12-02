# Apple App Store Reviews & App Scraper

Extract iOS App Store user reviews, star ratings, app versions, and app metadata from **any Apple Store country** — **zero proxy, zero headless browser, ultra-fast**.

## Key Business Use Cases

- **Competitor Pain-Point Mining**: Set `maxRatingFilter: 2` to extract 1-star and 2-star reviews from competitor apps and instantly see every feature gap users complain about.
- **Product & Release Monitoring**: Track user feedback by `appVersion` right after every new iOS release via scheduled n8n/Make/Apify runs.
- **AI Sentiment & RAG Analysis**: Clean structured JSON plus a `markdown` summary per review ready for LLMs and AI agents.

## Sample Output (JSON)

```json
{
  "reviewId": "1234567890",
  "appId": "6448311069",
  "appName": "ChatGPT",
  "country": "us",
  "rating": 5,
  "title": "Best daily AI assistant",
  "content": "Fast voice mode and super clean mobile UI...",
  "author": "alex_dev",
  "appVersion": "1.2026.320",
  "updatedAt": "2026-12-01T14:22:00-07:00"
}
```

## Pricing

Simple **Pay-Per-Event** pricing at **$1.00 per 1,000 App Store reviews** (`$0.001 / review`).
