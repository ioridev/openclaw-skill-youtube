#!/bin/bash
# Setup script for YouTube Summarizer skill

set -e

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$SKILL_DIR/venv"
REQUIREMENTS_FILE="$SKILL_DIR/requirements.txt"

echo "🔧 Setting up YouTube Summarizer skill..."

if ! command -v python3 &> /dev/null; then
    echo "❌ Python 3 not found. Please install Python 3.9+"
    exit 1
fi

PYTHON_VERSION=$(python3 --version | cut -d' ' -f2 | cut -d'.' -f1,2)
echo "✅ Python version: $PYTHON_VERSION"

if ! command -v yt-dlp &> /dev/null; then
    echo "❌ yt-dlp not found. Please install it before running setup:"
    echo "   brew install yt-dlp"
    exit 1
else
    echo "✅ yt-dlp found"
fi

if [ ! -d "$VENV_DIR" ]; then
    echo "📦 Creating virtual environment..."
    python3 -m venv "$VENV_DIR"
fi

echo "📦 Installing Python dependencies..."
source "$VENV_DIR/bin/activate"
python3 -m pip install --quiet --upgrade pip
python3 -m pip install --quiet -r "$REQUIREMENTS_FILE"

echo ""
echo "✅ Setup complete!"
echo ""
echo "Optional environment variables:"
echo "  export OPENCLAW_GATEWAY_TOKEN='...'"
echo "  export OPENCLAW_BASE_URL='http://localhost:3000/v1'"
echo "  export YOUTUBE_SUMMARIZER_MODEL='gpt-4o-mini'"
echo "  export CF_PROXY_URL='https://your-proxy.workers.dev/?url='  # optional"
echo ""
echo "Usage:"
echo "  youtube-summarizer --url 'https://youtube.com/watch?v=VIDEO_ID'"
echo "  youtube-summarizer --channel 'UC_x5XG1OV2P6uZZ5FSM9Ttw' --hours 24"
echo "  youtube-summarizer --config channels.json --daily --output /tmp/youtube_summary.json"
echo ""
echo "Add to PATH:"
echo "  export PATH=\"\$PATH:$HOME/.openclaw/skills/youtube-summarizer\""
