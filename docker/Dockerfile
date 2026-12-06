# QoSI TP3: imagem CORE (construída por docker/core.sh --build) + dependências das VNFs.
# Contexto de build = raiz do repositório (para copiar requirements.txt).
ARG CORE_VERSION=9.2.1
FROM core-emane:${CORE_VERSION}

# Ubuntu 24.04+ (PEP 668): permite o pip instalar no Python do sistema. Versões antigas do pip ignoram esta variável.
ENV PIP_BREAK_SYSTEM_PACKAGES=1

# Ferramentas de sistema. Os pacotes já existentes na imagem base (iproute2, iptables, tcpdump, ...) são ignorados.
RUN echo "iperf3 iperf3/start_daemon boolean false" | debconf-set-selections && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        # tráfego e diagnóstico
        iperf3 \
        traceroute \
        tcpdump \
        iproute2 \
        iputils-ping \
        # firewall (VNF de controlo de acessos) e marcação DSCP (VNF classificador)
        nftables \
        iptables \
        # análise de resultados nos testes
        jq \
        make \
        # Python do sistema + compilar o NetfilterQueue (VNF classificador)
        python3-pip \
        python3-dev \
        build-essential \
        libnetfilter-queue-dev \
        libnfnetlink-dev \
        # utilitários
        nano \
    && rm -rf /var/lib/apt/lists/*

# Dependências Python instaladas diretamente na imagem (mesmo requirements.txt usado fora do Docker).
# O CORE usa o seu próprio venv em /opt/core/venv, por isso não há interferência.
COPY requirements.txt /tmp/requirements.txt
COPY ./qos-vnf /workspace/qos-vnf/

RUN python3 -m pip install --no-cache-dir -r /tmp/requirements.txt && \
    python3 -c "import scapy, netfilterqueue, prometheus_client; print('deps OK')"

# config/qos.env usa este interpretador.
ENV PY=/usr/bin/python3

ENTRYPOINT ["/opt/core/venv/bin/core-daemon"]