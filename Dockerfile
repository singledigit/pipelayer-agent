FROM python:3.11-slim

WORKDIR /app

# Install system dependencies: AWS CLI, git, Node.js 20, curl, ssh
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl unzip git openssh-client \
    && curl "https://awscli.amazonaws.com/awscli-exe-linux-$(uname -m).zip" -o "awscliv2.zip" \
    && unzip -q awscliv2.zip \
    && ./aws/install \
    && rm -rf awscliv2.zip aws \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y nodejs \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy agent code
COPY pipelayer_agent/ pipelayer_agent/

# Configuration via environment variables
ENV CLAUDE_CODE_USE_BEDROCK=1
ENV WORKSPACE=/tmp/pipelayer

EXPOSE 8080

CMD ["uvicorn", "pipelayer_agent.main:app", "--host", "0.0.0.0", "--port", "8080"]
