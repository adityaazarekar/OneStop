FROM ubuntu:24.04
# Blood Browser v0.1.8 with local fail-closed patch 2ec56c6.
ENV TZ=Asia/Kolkata
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates curl fonts-liberation libatomic1 tzdata \
    && rm -rf /var/lib/apt/lists/*
COPY --chmod=755 blood-browser-linux-x64 /usr/local/bin/blood-browser
RUN echo "96ecddcd84b1fb12fdf40f6612acc2dad34dfedf7e86047b9cdedd40da19389c  /usr/local/bin/blood-browser" | sha256sum -c -
USER nobody
ENV HOME=/tmp
HEALTHCHECK --interval=5s --timeout=3s --start-period=10s --retries=10 CMD curl -fsS -H "Authorization: Bearer $BLOOD_BROWSER_TOKEN" http://127.0.0.1:9222/json/version | grep -q webSocketDebuggerUrl
ENTRYPOINT ["blood-browser", "serve", "--cdp", "--host", "0.0.0.0", "--port", "9222"]
