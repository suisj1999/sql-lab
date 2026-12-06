/** Talking to the backend: plain JSON calls and the SSE stream. */

/** Build an Error from an API error body. */
function toError(data, fallback) {
  const error = new Error(data.error || fallback);
  error.raw = data.raw || null;
  return error;
}

/** Call a JSON endpoint and return its payload. */
export async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw toError(data, `Request failed (HTTP ${response.status})`);
  }
  return data;
}

/** Parse one SSE frame into its event name and payload. */
function parseSseFrame(frame) {
  let event = 'message';
  const data = [];
  for (const line of frame.split('\n')) {
    if (line.startsWith('event:')) event = line.slice(6).trim();
    else if (line.startsWith('data:')) data.push(line.slice(5).trim());
  }
  if (!data.length) return null;
  try {
    return { event, data: JSON.parse(data.join('\n')) };
  } catch {
    return { event, data: {} };
  }
}

/**
 * Call a streaming endpoint and report the deltas as they arrive.
 *
 * @param {string} path The endpoint to call.
 * @param {object} body The request payload.
 * @param {function(string): void} onDelta Called with the text so far.
 * @param {AbortSignal} signal Cancels the request.
 * @returns {Promise<{data: object, text: string}>} The final payload and text.
 */
export async function streamApi(path, body, onDelta, signal) {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok || !response.body) {
    const data = await response.json().catch(() => ({}));
    throw toError(data, `Request failed (HTTP ${response.status})`);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  let text = '';
  let result = null;
  let failure = null;

  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let cut;
    while ((cut = buffer.indexOf('\n\n')) !== -1) {
      const frame = parseSseFrame(buffer.slice(0, cut));
      buffer = buffer.slice(cut + 2);
      if (!frame) continue;
      if (frame.event === 'delta') {
        text += frame.data.text || '';
        if (onDelta) onDelta(text);
      } else if (frame.event === 'done') {
        result = frame.data;
      } else if (frame.event === 'error') {
        failure = toError(frame.data, 'Generation failed');
      }
    }
  }

  if (failure) throw failure;
  if (!result) throw new Error('The connection closed before a complete result arrived.');
  return { data: result, text };
}
