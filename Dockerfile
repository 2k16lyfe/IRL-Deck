FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive HOME=/root
RUN apt-get update && apt-get install -y curl ca-certificates xvfb x11vnc novnc websockify python3-pip libgl1-mesa-dri ffmpeg
RUN curl -fL -o /tmp/obs.deb https://github.com/obsproject/obs-studio/releases/download/32.1.2/OBS-Studio-32.1.2-Ubuntu-24.04-x86_64.deb \
 && apt-get install -y /tmp/obs.deb && rm /tmp/obs.deb
RUN pip install --break-system-packages obsws-python yt-dlp
WORKDIR /app
RUN mkdir bin \
 && curl -fL https://github.com/bluenviron/mediamtx/releases/download/v1.23.0/mediamtx_v1.23.0_linux_amd64.tar.gz | tar xz -C bin mediamtx \
 && mkdir /tmp/n && curl -fL https://github.com/NOALBS/nginx-obs-automatic-low-bitrate-switching/releases/download/v2.21.3/noalbs-v2.21.3-x86_64-unknown-linux-musl.tar.gz | tar xz -C /tmp/n \
 && install "$(find /tmp/n -type f -name noalbs | head -1)" bin/noalbs
COPY toolkit.py configure.py ingests.py run.sh noalbs.template.json ./
RUN sed -i 's/\r$//' run.sh
CMD ["bash","-c","python3 configure.py && exec bash run.sh"]
