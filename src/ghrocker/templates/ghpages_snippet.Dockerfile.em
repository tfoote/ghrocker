ENV DEBIAN_FRONTEND=noninteractive
RUN echo "gem: --no-document" > /etc/gemrc && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
      build-essential \
      ca-certificates \
      curl \
      git \
      libffi-dev \
      libssl-dev \
      libyaml-dev \
      locales \
      nodejs \
      sudo \
      zlib1g-dev && \
    echo "en_US.UTF-8 UTF-8" > /etc/locale.gen && \
    locale-gen en_US.UTF-8 && \
    rm -rf /var/lib/apt/lists/*

ENV LANG=en_US.UTF-8 \
    LANGUAGE=en_US:en \
    LC_ALL=en_US.UTF-8 \
    GEM_HOME=/opt/ghrocker/bundle \
    BUNDLE_APP_CONFIG=/opt/ghrocker/bundle \
    PATH=/opt/ghrocker/bundle/bin:$PATH

RUN mkdir -p /opt/ghrocker/bundle && \
    printf '%s\n' \
      'source "https://rubygems.org"' \
      'gem "github-pages", ">= 232", group: :jekyll_plugins' \
      'gem "jekyll-include-cache"' \
      'gem "jekyll-octicons", "~> 14.2"' \
      'gem "webrick"' \
      'gem "faraday-retry"' \
      > /opt/ghrocker/Gemfile && \
    BUNDLE_GEMFILE=/opt/ghrocker/Gemfile bundle install && \
    chmod -R a+rX /opt/ghrocker

ENV BUNDLE_GEMFILE=/opt/ghrocker/Gemfile
ENV BUNDLE_FROZEN=true

RUN printf '%s\n' \
      '# frozen_string_literal: true' \
      'require "resolv"' \
      'module GhRockerResolvOfflineFix' \
      '  def getaddress(name)' \
      '    super' \
      '  rescue SystemCallError, SocketError => e' \
      '    raise Resolv::ResolvError, e.message' \
      '  end' \
      'end' \
      'Resolv::DNS.prepend(GhRockerResolvOfflineFix)' \
      > /opt/ghrocker/resolv_offline_fix.rb && \
    chmod a+r /opt/ghrocker/resolv_offline_fix.rb

ENV RUBYOPT=-r/opt/ghrocker/resolv_offline_fix

EXPOSE 4000
