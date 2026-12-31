export const getAssetPath = (path: string): string => {
  // BASE_URL is '/' under the dev server and '/static/' in the production build served
  // by FastAPI (the E2E build overrides it to '/' with `--base=/`).
  return `${import.meta.env.BASE_URL.replace(/\/$/, '')}${path}`;
};
