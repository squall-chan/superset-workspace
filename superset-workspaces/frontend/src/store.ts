/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */

/**
 * Current-workspace store.
 *
 * The active workspace is persisted in localStorage and broadcast to the
 * whole page via the `ws:current` DOM event, so the fetch interceptor and
 * every panel instance stay in sync without a shared React context. The
 * same value is mirrored into the ``ws_current`` cookie so the server-side
 * nav wrapper (nav.py) can show or hide the host categories without an API
 * round-trip (architecture §9).
 */

const CURRENT_KEY = "ws.current";
const COOKIE_KEY = "ws_current";
const REFRESH_EVENT = "ws:refresh";
const CHANGE_EVENT = "ws:current";

function writeCookie(slug: string | null): void {
  // 30-day cookie (not a session cookie): the server renders the nav from
  // ``ws_current``, and localStorage outlives the browser session — the
  // cookie must too, or a restored tab loses the nav categories.
  if (slug) {
    document.cookie = `${COOKIE_KEY}=${encodeURIComponent(slug)}; path=/; SameSite=Lax; Max-Age=2592000`;
  } else {
    document.cookie = `${COOKIE_KEY}=; path=/; SameSite=Lax; Max-Age=0`;
  }
}

export function getCurrentWorkspace(): string | null {
  return window.localStorage.getItem(CURRENT_KEY);
}

export function setCurrentWorkspace(slug: string | null): void {
  if (slug) {
    window.localStorage.setItem(CURRENT_KEY, slug);
  } else {
    window.localStorage.removeItem(CURRENT_KEY);
  }
  writeCookie(slug);
  window.dispatchEvent(new Event(CHANGE_EVENT));
}

export function onChangeCurrent(callback: () => void): () => void {
  window.addEventListener(CHANGE_EVENT, callback);
  return () => window.removeEventListener(CHANGE_EVENT, callback);
}

export function notifyRefresh(): void {
  window.dispatchEvent(new Event(REFRESH_EVENT));
}

export function onRefresh(callback: () => void): () => void {
  window.addEventListener(REFRESH_EVENT, callback);
  return () => window.removeEventListener(REFRESH_EVENT, callback);
}
