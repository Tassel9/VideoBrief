# BUGFIX: Generated File Downloads Used Frontend Origin

## Symptom

Generated `.docx` files downloaded from the agent result card opened as blank documents in WPS.

## Root Cause

The downloaded file in `Downloads` was only 624 bytes and contained the Vite `index.html`, not OOXML content. The download card used the relative backend path directly, so the browser requested `/documents/download/...` from the Vite frontend origin instead of `VITE_DOCFLOW_API_BASE_URL`.

## Fix

- Build download links from the configured API base URL for relative download paths.
- Preserve absolute download URLs unchanged.
- Use the same resolved URL for both the download button and copy-link action.
- Add frontend tests covering relative URL resolution, absolute URL passthrough, rendered href, and copied URL.

## Verification

- `npm test -- DownloadCard`
- `npm test`
- `npm run build` was attempted, but the existing frontend typecheck currently stops on unrelated `App.tsx` unused locals and `ConfigPanel.tsx` fallback skill typing errors.
