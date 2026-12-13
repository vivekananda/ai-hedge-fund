#!/bin/bash

PORT=5178
echo "Attempting to restart frontend on port $PORT..."

export PATH="$HOME/.local/bin:$HOME/.local/node/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v npm >/dev/null 2>&1 && [ -s "$HOME/.nvm/nvm.sh" ]; then
  . "$HOME/.nvm/nvm.sh"
fi

# Find and kill any process listening on the port
PID=$(lsof -t -i :$PORT -sTCP:LISTEN)
if [ -n "$PID" ]; then
  echo "Killing existing process $PID on port $PORT..."
  kill -9 $PID
  sleep 1
else
  echo "No process running on port $PORT."
fi

# Start Vite frontend
echo "Starting frontend dev server..."
cd app/frontend
nohup npm run dev -- --port $PORT > ../../frontend.log 2>&1 &

echo "Frontend started in background. Logs are written to frontend.log"
echo "URL: http://localhost:$PORT"
