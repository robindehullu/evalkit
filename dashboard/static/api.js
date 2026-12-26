/* The server's API. A failed request throws ApiError with the HTTP status and the server's message; nothing else is
   caught here. POSTs carry the dashboard token (data/dashboard-token on the machine evalkit runs on), asked for once and kept in this
   browser. */
const TOKEN_KEY = "evalkit-token";

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function request(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch (e) {
    if (e instanceof TypeError) throw new ApiError(0, "cannot reach the dashboard server");
    throw e;
  }
  let body = null;
  try {
    body = await response.json();
  } catch (e) {
    if (!(e instanceof SyntaxError)) throw e;
  }
  if (!response.ok) throw new ApiError(response.status, body?.error ?? response.statusText);
  return body;
}

export const get = path => request(path);

function askToken(again) {
  const t = window.prompt((again ? "That token was not accepted.\n\n" : "") +
    "Queue changes need the dashboard token: the file data/dashboard-token on the machine evalkit runs on.\nPaste it here (kept in this browser).");
  if (!t) throw new ApiError(401, "no token entered");
  localStorage.setItem(TOKEN_KEY, t.trim());
  return t.trim();
}

/** POST /api/queue/<action>; asks for the token when it has none or the server refuses it */
export async function post(action, body = {}) {
  let token = localStorage.getItem(TOKEN_KEY) || askToken(false);
  for (let attempt = 0; ; attempt++) {
    try {
      return await request("/api/queue/" + action, {
        method: "POST", body: JSON.stringify(body),
        headers: {"Content-Type": "application/json", "X-Evalkit": "1", "X-Evalkit-Token": token},
      });
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 401 || attempt) throw e;
      localStorage.removeItem(TOKEN_KEY);
      token = askToken(true);
    }
  }
}
