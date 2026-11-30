"use client";

import { io, type Socket } from "socket.io-client";
import { API_URL } from "./api";

let socket: Socket | null = null;

/** One shared connection per tab; Socket.IO reconnects on its own. */
export function getSocket(): Socket {
  if (!socket) socket = io(API_URL, { transports: ["websocket", "polling"] });
  return socket;
}
