# Owned by the app template (https://github.com/Tim-Conrad/app-template). Do not edit in an
# app: `app-sync` overwrites it. Changes for one app go into ./local.nix.
#
# Outputs:
#   packages.image      the Docker image, built by Nix (streamLayeredImage, no Dockerfile)
#   packages.frontend   the built PWA (Vite); custom: the site from local.nix, if any
#   packages.venv       the Python environment from backend/uv.lock (uv2nix)      [fullstack]
#   checks.*            lint, types, tests, image build: `nix flake check`
#   apps.load           build the image and `docker load` it; prints the image reference
#   apps.gen-api        regenerate frontend/src/api/{openapi.json,schema.d.ts}  [fullstack]
#   checks.icons        the manifest's icon URLs carry the content of the icons (icon-urls.py)
#   apps.icons          PNG icons from frontend/public/icon.svg (custom: local.iconDir)
#   apps.dep-guard      lock files: no new vulnerability, foreign source or fresh flake pin
#   apps.biome/ruff     the pinned linters (git hooks in .githooks use them)
#   devShells.default   `direnv allow` / `nix develop`
{
  inputs,
  name,
  profile,
}:
let
  system = "x86_64-linux";
  pkgs = inputs.nixpkgs.legacyPackages.${system};
  inherit (pkgs) lib;
  fs = lib.fileset;
  fullstack = profile == "fullstack";
  # custom: the app keeps its own runtime (a game without React, a Node service, a page built by
  # a script). local.nix says what goes into the image (`site` or `service`); the template still
  # gives it the image, the version, papercuts, the device viewer, the gates and the updates.
  custom = profile == "custom";

  # local.nix may ask for `tpl` (helpers below) besides pkgs, lib and inputs.
  localFn = import ./local.nix;
  local = {
    runtimePackages = [ ];
    env = { };
    checks = { };
    pythonOverlay = _final: _prev: { };
    workingDir = "/data";
    # custom: static files to serve (a derivation or a path), or a service:
    #   { cmd = [ ... ]; health = [ "CMD" ... ]; } (health: a Docker healthcheck test).
    site = null;
    service = null;
    # HTML pages (relative to the site) that get the papercuts tag when PAPERCUTS_URL is set.
    papercutsPages = [ "index.html" ];
    # false: no two-finger long press opens the papercuts panel (data-gesture="off"), for pages
    # played with two fingers such as games. The tab and a #papercut link still open it.
    papercutsGesture = true;
    # Unknown paths of a site get index.html (client-side routes of an SPA); false: a 404.
    spaFallback = true;
    # Where icon.svg lives and the PNG icons go (`nix run .#icons`).
    iconDir = if custom then "." else "frontend/public";
    # Extra tools, environment variables and shell code for the dev shell.
    devPackages = [ ];
    devEnv = { };
    devShellHook = "";
    # Folders in the image owned by uid 1000, e.g. [ "data/shots" ] for a named volume mounted
    # there (Docker copies the owner into a new volume).
    dataDirs = [ ];
  }
  // localFn (
    builtins.intersectAttrs (builtins.functionArgs localFn) {
      inherit
        pkgs
        lib
        inputs
        tpl
        ;
    }
  );

  # The version every app shows: the date of the commit and its short hash, e.g.
  # 2026.11.15+8682f7b. Nothing to bump by hand; a dirty tree ends in "-dirty".
  self = inputs.self;
  d = self.lastModifiedDate or "19700101000000";
  rev = self.shortRev or (self.dirtyShortRev or "unknown");
  version = "${builtins.substring 0 4 d}.${builtins.substring 4 2 d}.${builtins.substring 6 2 d}+${rev}";

  nodejs = pkgs.nodejs_24;
  python = pkgs.python314;
  biome = pkgs.biome;
  ruff = pkgs.ruff;

  # ---------- frontend ----------
  junk = dir: [
    (fs.maybeMissing (dir + "/node_modules"))
    (fs.maybeMissing (dir + "/dist"))
    (fs.maybeMissing (dir + "/.venv"))
    (fs.maybeMissing (dir + "/.pytest_cache"))
    (fs.maybeMissing (dir + "/.ruff_cache"))
  ];
  # A folder of the repo without build output and caches.
  cleanSrc =
    dir:
    fs.toSource {
      root = dir;
      fileset = fs.difference dir (fs.unions (junk dir));
    };
  mkFrontend =
    {
      pname,
      script,
      install,
      env ? { },
      src ? cleanSrc ../frontend,
      nativeBuildInputs ? [ ],
    }:
    pkgs.buildNpmPackage {
      inherit pname nodejs src;
      npmDeps = pkgs.importNpmLock { npmRoot = src; };
      version = "0";
      npmConfigHook = pkgs.importNpmLock.npmConfigHook;
      nativeBuildInputs = [ biome ] ++ nativeBuildInputs;
      npmBuildScript = script;
      env = {
        CI = "1";
      }
      // env;
      installPhase = ''
        runHook preInstall
        ${install}
        runHook postInstall
      '';
    };
  frontend =
    if custom then
      (
        if local.site == null || lib.isDerivation local.site then
          local.site
        else
          pkgs.runCommand "${name}-site" { } "cp -r ${local.site} $out"
      )
    else
      mkFrontend {
        pname = "${name}-frontend";
        script = "build";
        install = "cp -r dist $out";
        env.VITE_APP_VERSION = version;
      };
  frontendCheck = mkFrontend {
    pname = "${name}-frontend-check";
    script = "check";
    install = "touch $out";
  };

  # Helpers for nix/local.nix (ask for them with `{ pkgs, lib, inputs, tpl }:`).
  tpl = {
    inherit
      version
      nodejs
      python
      biome
      ruff
      cleanSrc
      ;
    # fullstack: the backend's Python environment with the dev dependencies (for extra checks).
    devVenv = if fullstack then backend.devVenv else null;
    # An npm project of the repo (needs its package-lock.json), e.g. a Vite build:
    #   tpl.npmBuild { src = tpl.cleanSrc ../.; }        -> dist/ as the site
    #   tpl.npmBuild { src = ...; script = "test"; install = "touch $out"; }   -> a check
    # VITE_APP_VERSION and APP_VERSION are set to the version.
    npmBuild =
      {
        src,
        script ? "build",
        install ? "cp -r dist $out",
        env ? { },
        pname ? "${name}-${script}",
        nativeBuildInputs ? [ ],
      }:
      mkFrontend {
        inherit
          src
          script
          install
          pname
          nativeBuildInputs
          ;
        env = {
          VITE_APP_VERSION = version;
          APP_VERSION = version;
        }
        // env;
      };
    # A check that runs a command in a copy of `src` (no network), e.g.
    #   tpl.runCheck "unit" (tpl.cleanSrc ../.) [ pkgs.nodejs ] "node --test test/"
    # It fails after 30 minutes: a test that waits for a browser or the network never hangs
    # `nix flake check` (the sandbox has neither).
    runCheck =
      checkName: src: inputs: cmd:
      pkgs.runCommand "${name}-${checkName}" { nativeBuildInputs = inputs; } ''
        cp -r ${src} src
        chmod -R u+w src
        cd src
        export HOME=$TMPDIR
        timeout --kill-after=30 1800 ${pkgs.bash}/bin/bash -e -o pipefail -c ${lib.escapeShellArg cmd} \
          || { rc=$?; [ $rc -ne 124 ] || echo "${checkName}: timed out after 30 minutes" >&2; exit $rc; }
        touch $out
      '';
  };

  # ---------- backend (fullstack) ----------
  backend = lib.optionalAttrs fullstack (
    let
      workspace = inputs.uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ../backend; };
      overlay = workspace.mkPyprojectOverlay { sourcePreference = "wheel"; };
      project = (lib.importTOML ../backend/pyproject.toml).project.name;
      appSrc = _final: prev: {
        ${project} = prev.${project}.overrideAttrs {
          src = fs.toSource {
            root = ../backend;
            fileset = fs.difference ../backend (
              fs.unions ([ (fs.maybeMissing ../backend/tests) ] ++ junk ../backend)
            );
          };
        };
      };
      pythonSet =
        (pkgs.callPackage inputs.pyproject-nix.build.packages { inherit python; }).overrideScope
          (
            lib.composeManyExtensions [
              inputs.pyproject-build-systems.overlays.wheel
              overlay
              appSrc
              local.pythonOverlay
            ]
          );
    in
    {
      venv = pythonSet.mkVirtualEnv "${name}-env" workspace.deps.default;
      devVenv = pythonSet.mkVirtualEnv "${name}-dev-env" workspace.deps.all;
      checkSrc = fs.toSource {
        root = ../.;
        fileset = fs.unions [
          (fs.difference ../backend (fs.unions (junk ../backend)))
          ../frontend/src/api/openapi.json
        ];
      };
    }
  );

  # ---------- image ----------
  envList = lib.mapAttrsToList (k: v: "${k}=${toString v}") local.env;
  usageJs = pkgs.runCommand "usage-js" { } ''
    mkdir -p $out
    cp ${./usage/usage.js} $out/usage.js
    echo "${(builtins.fromJSON (builtins.readFile ./usage/usage.json)).sha256}  $out/usage.js" | sha256sum -c --quiet
  '';
  baseEnv = [
    "APP_VERSION=${version}"
    "USAGE_APP=${name}"
    "USAGE_JS=${usageJs}/usage.js"
    "TZ=Europe/Berlin"
    "TZDIR=${pkgs.tzdata}/share/zoneinfo"
    "SSL_CERT_FILE=${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt"
  ];
  labels = {
    "org.opencontainers.image.title" = name;
    "org.opencontainers.image.version" = version;
    "org.opencontainers.image.revision" = self.rev or (self.dirtyRev or "unknown");
    "t7d.app-template.profile" = profile;
  };

  # The device viewer for sites that are not built from the template's frontend (custom).
  devViewer = pkgs.runCommand "${name}-dev-viewer" { nativeBuildInputs = [ pkgs.esbuild ]; } ''
    mkdir -p src/dev $out
    cp ${./dev-viewer.ts} src/dev/viewer.ts
    echo 'export const APP_VERSION = "${version}";' > src/version.ts
    esbuild src/dev/viewer.ts --bundle --format=esm --minify --outfile=$out/dev-viewer.js
    cat > $out/dev.html <<'HTML'
    <!doctype html>
    <html lang="en"><head><meta charset="UTF-8" /><meta name="viewport" content="width=device-width, initial-scale=1" />
    <meta name="robots" content="noindex" /><title>${name} · devices</title></head>
    <body><div id="viewer"></div><script type="module" src="/dev-viewer.js"></script></body></html>
    HTML
  '';
  # Static sites (static and custom profiles) are served by nginx straight from the Nix store.
  # At start, serve-static writes the few files that depend on the container's environment into
  # /tmp/pages, which nginx looks at first: the pages of local.papercutsPages with the papercuts
  # tag (only when PAPERCUTS_URL is set), /version.json, and the device viewer /dev.html (only
  # with DEV_TOOLS=1). Hashed files under /assets are cached for a year, everything else is
  # revalidated (index.html, sw.js, the manifest, icons), so a deploy reaches every phone.
  # (static-web-server refuses symlinks out of its root, so it cannot serve an overlay.)
  siteRoot =
    if frontend == null then
      throw "nix/local.nix of a custom app sets `site` (static files) or `service`"
    else
      frontend;
  iconUrls = "${python}/bin/python3 -I ${./icon-urls.py}";
  stampedManifests =
    pkgs.runCommand "${name}-manifests" { }
      "mkdir $out\n${lib.optionalString custom "${iconUrls} stamp ${siteRoot} $out"}";
  serveStatic = serve siteRoot stampedManifests;
  serve =
    site: manifests:
    let
      etags = pkgs.runCommand "${name}-etags" { } "${python}/bin/python3 -I ${./etags.py} ${site} > $out";
    in
    pkgs.writeShellApplication {
      name = "serve-static";
      runtimeInputs = [
        pkgs.coreutils
        pkgs.gnused
        pkgs.findutils
      ];
      text = ''
        site=${site}
        pages=/tmp/pages
        rm -rf "$pages" /tmp/nginx
        mkdir -p "$pages" /tmp/nginx
        cp -r --no-preserve=mode ${manifests}/. "$pages/"
        url=''${PAPERCUTS_URL:-}
        url=''${url%/}
        repo=''${PAPERCUTS_REPO:-${name}}
        inject=0
        case "$url" in
          "") ;;
          http://* | https://*)
            if [[ $url =~ ^https?://[A-Za-z0-9._:-]+$ && $repo =~ ^[A-Za-z0-9._/-]+$ ]]; then
              inject=1
              echo "serve-static: papercuts widget from $url"
            else
              echo "serve-static: PAPERCUTS_URL or PAPERCUTS_REPO is not plain; no papercuts widget" >&2
            fi
            ;;
          *) echo "serve-static: PAPERCUTS_URL must start with http:// or https://; no papercuts widget" >&2 ;;
        esac
        if [ "$inject" = 1 ]; then
          list=(${lib.escapeShellArgs local.papercutsPages})
          extra=${lib.escapeShellArg (lib.optionalString (!local.papercutsGesture) " data-gesture=\"off\"")}
          for page in "''${list[@]}"; do
            [ -f "$site/$page" ] || continue
            mkdir -p "$(dirname "$pages/$page")"
            sed "0,/<\/head>/s||<script src=\"$url/papercuts.js\" data-repo=\"$repo\"$extra></script></head>|" "$site/$page" > "$pages/$page"
          done
        fi
        usage_url=''${USAGE_URL:-}
        usage_app=''${USAGE_APP:-}
        usageloc=""
        if [[ -n $usage_url ]]; then
          token=""
          [[ -r ''${USAGE_TOKEN_FILE:-/nonexistent} ]] && token=$(tr -d '[:space:]' < "$USAGE_TOKEN_FILE")
          if [[ $usage_url =~ ^https?://[A-Za-z0-9._-]+(:[0-9]+)?/[A-Za-z0-9/._-]*$ && $usage_app =~ ^[a-z][a-z0-9-]{1,31}$ && $token =~ ^[A-Za-z0-9._~-]{32,256}$ ]]; then
            echo "serve-static: usage events to $usage_url"
            mkdir -p "$pages/_usage"
            cp ${usageJs}/usage.js "$pages/_usage/usage.js"
            usagepages=(${lib.escapeShellArgs local.papercutsPages})
            for page in "''${usagepages[@]}"; do
              src="$site/$page"
              [ -f "$pages/$page" ] && src="$pages/$page"
              [ -f "$src" ] || continue
              mkdir -p "$(dirname "$pages/$page")"
              sed "0,/<\/head>/s||<script src=\"/_usage/usage.js\" data-app=\"$usage_app\" data-version=\"${version}\" defer></script></head>|" "$src" > "$pages/$page.usage"
              mv "$pages/$page.usage" "$pages/$page"
            done
            usageloc="location = /_usage/v1/logs { limit_except POST { deny all; } client_max_body_size 256k; resolver 127.0.0.11 valid=30s ipv6=off; set \$usage_upstream $usage_url; proxy_pass \$usage_upstream; proxy_set_header Authorization \"Bearer $token\"; proxy_set_header Cookie \"\"; proxy_connect_timeout 2s; proxy_send_timeout 2s; proxy_read_timeout 2s; error_page 502 503 504 =202 /_usage/accepted; }
            location = /_usage/accepted { internal; return 202; }"
          else
            echo "serve-static: USAGE_URL, USAGE_APP or the token in USAGE_TOKEN_FILE is not plain; no usage script" >&2
          fi
        fi
        # The version of this build for pages without a build step: GET /version.json.
        [ -e "$site/version.json" ] || printf '{"version":"%s"}\n' "${version}" > "$pages/version.json"
        devloc="location = /dev.html { return 404; }"
        if [ "''${DEV_TOOLS:-}" = 1 ]; then
          devloc=""
          ${lib.optionalString custom ''cp ${devViewer}/dev.html ${devViewer}/dev-viewer.js "$pages/"''}
        fi
        fallback=$site/index.html
        [ -f "$pages/index.html" ] && fallback=$pages/index.html
        ${lib.optionalString (!local.spaFallback) "fallback="}
        etag_of() { printf "'\"%s\"'" "$(sha256sum < "$1" | cut -c1-32)"; }
        fallback_etag='""'
        [ ! -f "$fallback" ] || fallback_etag=$(etag_of "$fallback")
        {
          echo "map \$uri \$page_etag { default \$site_etag;"
          while IFS= read -r -d "" page; do
            uri=$(printf '%s' "/''${page#"$pages"/}" | sed 's/["\\]/\\&/g')
            echo "\"$uri\" $(etag_of "$page");"
            [[ $uri != *index.html ]] || echo "\"''${uri%index.html}\" $(etag_of "$page");"
          done < <(find "$pages" -type f -print0)
          echo "}"
          echo "map \$page_etag \$etag { default \$page_etag; \"\" $fallback_etag; }"
        } > /tmp/nginx/etags.conf
        tryfiles="$pages\$uri $pages\''${uri}index.html $site\$uri $site\''${uri}index.html $fallback =404"
        cat > /tmp/nginx/nginx.conf <<NGINX
        daemon off;
        worker_processes 1;
        pid /tmp/nginx/nginx.pid;
        error_log stderr warn;
        events { worker_connections 256; }
        http {
          include ${pkgs.nginx}/conf/mime.types;
          types { application/manifest+json webmanifest; text/javascript mjs; }
          default_type application/octet-stream;
          access_log off;
          server_tokens off;
          absolute_redirect off;
          sendfile on;
          etag off;
          if_modified_since off;
          include ${etags};
          include /tmp/nginx/etags.conf;
          map "\$etag \$http_if_none_match" \$unchanged { default 0; "~^(\"[0-9a-f]+\") .*\1" 1; }
          map \$status \$cache_page { default no-store; "~^[23]" no-cache; }
          map \$status \$cache_hashed { default no-store; "~^(200|206|304)" "public, max-age=31536000, immutable"; }
          gzip on;
          gzip_types text/css text/javascript application/javascript application/json image/svg+xml application/manifest+json;
          client_body_temp_path /tmp/nginx/body;
          proxy_temp_path /tmp/nginx/proxy;
          fastcgi_temp_path /tmp/nginx/fastcgi;
          uwsgi_temp_path /tmp/nginx/uwsgi;
          scgi_temp_path /tmp/nginx/scgi;
          server {
            listen 8000;
            root /;
            disable_symlinks off;
            autoindex off;
            add_header Cache-Control no-store always;
            location = /health { access_log off; default_type text/plain; return 200 "ok\n"; }
            $devloc
            $usageloc
            location ^~ /assets/ {
              add_header Cache-Control \$cache_hashed always;
              add_header ETag \$etag;
              add_header Last-Modified "";
              if (\$unchanged) { return 304; }
              try_files $site\$uri =404;
            }
            location / {
              add_header Cache-Control \$cache_page always;
              add_header ETag \$etag;
              add_header Last-Modified "";
              if (\$unchanged) { return 304; }
              try_files $tryfiles;
            }
            # A folder without the slash: redirect, so relative links in its index.html work.
            # (The if always returns: an if that matches without returning would drop try_files.)
            location ~ [^/]\$ {
              add_header Cache-Control \$cache_page always;
              add_header ETag \$etag;
              add_header Last-Modified "";
              if (\$unchanged) { return 304; }
              if (-d $site\$uri) { return 301 \$uri/; }
              try_files $tryfiles;
            }
          }
        }
        NGINX
        exec ${pkgs.nginx}/bin/nginx -e stderr -c /tmp/nginx/nginx.conf
      '';
    };
  staticConfig = {
    User = "1000:1000";
    Cmd = [ (lib.getExe serveStatic) ];
    Env = baseEnv ++ envList;
    ExposedPorts."8000/tcp" = { };
    Healthcheck = {
      Test = [
        "CMD"
        "${pkgs.curlMinimal}/bin/curl"
        "-fsS"
        "-o"
        "/dev/null"
        "http://127.0.0.1:8000/health"
      ];
      Interval = 30000000000;
      Timeout = 5000000000;
      Retries = 3;
    };
    Labels = labels;
  };
  serviceConfig = lib.optionalAttrs (local.service != null) {
    User = "1000:1000";
    WorkingDir = local.workingDir;
    Cmd = local.service.cmd;
    Env = baseEnv ++ envList;
    ExposedPorts."8000/tcp" = { };
    Healthcheck = {
      Test = local.service.health;
      Interval = 30000000000;
      Timeout = 5000000000;
      StartPeriod = 20000000000;
      Retries = 3;
    };
    Labels = labels;
  };

  image = pkgs.dockerTools.streamLayeredImage {
    inherit name;
    # tag = null: the tag is the hash of the image, so two worktrees never share a tag.
    # The lab retags the loaded image as <name>:latest (lab-ctl).
    tag = null;
    contents = [
      pkgs.cacert
      pkgs.tzdata
      usageJs
    ]
    ++ local.runtimePackages;
    fakeRootCommands = ''
      mkdir -p data tmp etc
      chown 1000:1000 data
      chmod 1777 tmp
      # A name for uid 1000: ssh, git and others refuse to run for a user without one.
      [ -e etc/passwd ] || printf 'root:x:0:0::/root:/noshell\napp:x:1000:1000::/data:/noshell\nnobody:x:65534:65534::/:/noshell\n' > etc/passwd
      [ -e etc/group ] || printf 'root:x:0:\napp:x:1000:\nusers:x:100:\nnobody:x:65534:\n' > etc/group
      ${lib.concatMapStrings (d: ''
        mkdir -p ${lib.escapeShellArg d}
        chown 1000:1000 ${lib.escapeShellArg d}
      '') local.dataDirs}
    '';
    config =
      if fullstack then
        {
          User = "1000:1000";
          WorkingDir = local.workingDir;
          Cmd = [
            "${backend.venv}/bin/uvicorn"
            "app.main:create_app"
            "--factory"
            "--host"
            "0.0.0.0"
            "--port"
            "8000"
            "--proxy-headers"
            "--no-server-header"
          ];
          Env =
            baseEnv
            ++ [
              # `docker exec <app> python ...` finds the app's environment; /bin holds the
              # runtimePackages of nix/local.nix (node, git, ...).
              "PATH=${backend.venv}/bin:/bin"
              "STATIC_DIR=${frontend}"
              "DATA_DIR=/data"
              # X-Forwarded-* only from Traefik's network on the lab (lab-ctl creates `proxy` as
              # 172.30.0.0/24); any other container could otherwise fake its client address.
              "FORWARDED_ALLOW_IPS=172.30.0.0/24"
              "PYTHONUNBUFFERED=1"
              "PYTHONDONTWRITEBYTECODE=1"
            ]
            ++ envList;
          ExposedPorts."8000/tcp" = { };
          Healthcheck = {
            Test = [
              "CMD"
              "${backend.venv}/bin/python"
              "-c"
              "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"
            ];
            Interval = 30000000000;
            Timeout = 5000000000;
            StartPeriod = 20000000000;
            Retries = 3;
          };
          Labels = labels;
        }
      else if local.service != null then
        serviceConfig
      else
        staticConfig;
  };

  # ---------- apps ----------
  app = drv: {
    type = "app";
    program = lib.getExe drv;
  };
  load = pkgs.writeShellApplication {
    name = "load";
    runtimeInputs = [
      pkgs.docker-client
      pkgs.gnugrep
      pkgs.coreutils
    ];
    text = ''
      # Build the image, load it into Docker, print the reference (name:tag).
      ref=$(${image} | docker load | grep -oP '(?<=Loaded image: ).*' | tail -1)
      [ -n "$ref" ] || { echo "load: docker load printed no image" >&2; exit 1; }
      echo "$ref"
    '';
  };
  iconFolder = ../. + "/${local.iconDir}";
  iconSrc = fs.toSource {
    root = iconFolder;
    fileset = fs.unions [
      (fs.maybeMissing (iconFolder + "/icon.svg"))
      (fs.maybeMissing (iconFolder + "/icons"))
    ];
  };
  icons = pkgs.writeShellApplication {
    name = "icons";
    runtimeInputs = [ pkgs.librsvg ];
    text = ''
      # PNG icons for the PWA from ${local.iconDir}/icon.svg (run in the repo root).
      cd ${lib.escapeShellArg local.iconDir}
      mkdir -p icons
      rsvg-convert -w 192 -h 192 icon.svg -o icons/icon-192.png
      rsvg-convert -w 512 -h 512 icon.svg -o icons/icon-512.png
      rsvg-convert -w 180 -h 180 -b "$(grep -oP 'data-bg="\K[^"]+' icon.svg || echo '#ffffff')" icon.svg -o icons/apple-touch-icon.png
      # maskable: the icon at 80% on a full square, so Android can cut any shape out of it
      tmp=$(mktemp -d)
      rsvg-convert -w 410 -h 410 icon.svg -o "$tmp/inner.png"
      ${pkgs.imagemagick}/bin/magick -size 512x512 "xc:$(grep -oP 'data-bg="\K[^"]+' icon.svg || echo '#ffffff')" "$tmp/inner.png" -gravity center -composite -define png:exclude-chunks=date,time icons/maskable-512.png
      rm -r "$tmp"
      sha256sum icon.svg | cut -d" " -f1 > icons/source.sha256
      echo "icons written to ${local.iconDir}/icons"
    '';
  };
  npmSync = pkgs.writeShellApplication {
    name = "npm-sync";
    runtimeInputs = [
      nodejs
      pkgs.coreutils
    ];
    text = ''
      for d in "$@"; do
        [ -f "$d/package-lock.json" ] || continue
        want="$(sha256sum "$d/package-lock.json" | cut -d" " -f1)"
        have="$(cat "$d/node_modules/.lock-sha256" 2>/dev/null || true)"
        if [ "$want" != "$have" ]; then
          (cd "$d" && npm ci --no-audit --no-fund --loglevel=error)
          echo "$want" >"$d/node_modules/.lock-sha256"
        fi
      done
    '';
  };
  genApi = pkgs.writeShellApplication {
    name = "gen-api";
    runtimeInputs = [
      nodejs
      biome
    ]
    ++ lib.optional fullstack backend.devVenv;
    text = ''
      # frontend/src/api/openapi.json from the FastAPI app, then schema.d.ts from it.
      [ -d backend ] && [ -d frontend ] || { echo "gen-api: run in the repo root" >&2; exit 1; }
      ${lib.getExe npmSync} frontend
      (cd backend && DATA_DIR="$(mktemp -d)" python -m app.openapi) > frontend/src/api/openapi.json
      (cd frontend && npm run --silent gen:api)
      echo "frontend/src/api/openapi.json and schema.d.ts are up to date"
    '';
  };
  freezePins = pkgs.writeShellApplication {
    name = "freeze-pins";
    runtimeInputs = [ pkgs.git ];
    text = "exec ${python}/bin/python3 ${./freeze-pins.py} \"$@\"";
  };
  depGuard = pkgs.writeShellApplication {
    name = "dep-guard";
    runtimeInputs = [
      pkgs.osv-scanner
      pkgs.git
    ];
    text = "exec ${python}/bin/python3 ${./dep-guard.py} \"$@\"";
  };
in
{
  packages.${system} = {
    inherit image;
    version = pkgs.writeText "${name}-version" version;
    default = image;
  }
  // lib.optionalAttrs (frontend != null) { inherit frontend; }
  // lib.optionalAttrs fullstack { inherit (backend) venv; };

  checks.${system} = {
    image = image;
    icons = pkgs.runCommand "${name}-icons-check" { } ''
      ${lib.optionalString (builtins.pathExists iconFolder) "${iconUrls} source ${iconSrc}"}
      ${lib.optionalString (frontend != null)
        "${iconUrls} check ${frontend} ${
          lib.optionalString (custom && local.service == null) stampedManifests
        }"
      }
      touch $out
    '';
  }
  // lib.optionalAttrs (!fullstack && local.service == null) {
    usage-static =
      pkgs.runCommand "${name}-usage-static"
        {
          nativeBuildInputs = [
            pkgs.python3
            pkgs.curlMinimal
          ];
        }
        ''
          printf '%s' tok_0123456789abcdef0123456789abcdef > token
          cat > intake.py <<'PY'
          import http.server
          class H(http.server.BaseHTTPRequestHandler):
              def do_POST(self):
                  self.rfile.read(int(self.headers["Content-Length"]))
                  with open("got", "a") as f:
                      f.write(f"{self.headers.get('Authorization')}|{self.headers.get('Cookie')}\n")
                  self.send_response(200)
                  self.send_header("Content-Length", "2")
                  self.end_headers()
                  self.wfile.write(b"{}")
              def log_message(self, *a):
                  pass
          http.server.HTTPServer(("127.0.0.1", 47400), H).serve_forever()
          PY
          python3 -I intake.py &
          intake=$!
          USAGE_URL=http://127.0.0.1:47400/v1/logs USAGE_APP=demo USAGE_TOKEN_FILE=$PWD/token ${lib.getExe serveStatic} &
          for _ in $(seq 150); do (exec 3<> /dev/tcp/127.0.0.1/47400) 2> /dev/null && up=1 && break; sleep 0.2; done
          [ "''${up:-}" = 1 ] || { echo "the test intake on port 47400 did not answer within 30 s"; exit 1; }
          for _ in $(seq 50); do curl -fs http://127.0.0.1:8000/health > /dev/null && break; sleep 0.2; done
          curl -fs -o page.html http://127.0.0.1:8000/
          grep -q 'data-app="demo"' page.html
          (cd ${stampedManifests} && find . -name '*.webmanifest') | while read -r m; do
            curl -fs "http://127.0.0.1:8000/$m" | cmp - "${stampedManifests}/$m"
          done
          curl -fs http://127.0.0.1:8000/_usage/usage.js | cmp -s - ${usageJs}/usage.js
          code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -H 'Cookie: authelia_session=x' -d '{}' http://127.0.0.1:8000/_usage/v1/logs)
          echo "intake up: $code"
          [ "$code" = 200 ]
          grep -qx 'Bearer tok_0123456789abcdef0123456789abcdef|None' got
          [ "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/_usage/v1/logs)" = 403 ]
          kill $intake
          start=$(date +%s%N)
          code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d '{}' http://127.0.0.1:8000/_usage/v1/logs)
          took=$(( ($(date +%s%N) - start) / 1000000 ))
          echo "intake down: $code in $took ms"
          [ "$code" = 202 ] && [ "$took" -lt 2500 ]
          touch $out
        '';
  }
  // lib.optionalAttrs (!fullstack && local.service == null) {
    deploys =
      let
        build =
          mark:
          pkgs.runCommand "deploys-site-${mark}" { } ''
            mkdir -p $out/sub $out/assets
            for f in index.html other.html sub/index.html sw.js files.json 'a $b"c.txt' Case.txt case.txt Ä.txt; do
              printf '<html><head></head>%s %02000d</html>' "$f ${mark}" 0 > "$out/$f"
            done
            printf '%02000d' 0 > $out/same.txt
            echo 1 > $out/assets/app-${mark}.js
          '';
        server = mark: lib.getExe (serve (build mark) pkgs.emptyDirectory);
      in
      pkgs.runCommand "${name}-deploys" { } ''
        ${python}/bin/python3 -I ${./check-deploys.py} ${server "AAAAAAAA"} ${server "BBBBBBBB"}
        touch $out
      '';
  }
  // lib.optionalAttrs (!custom) { frontend = frontendCheck; }
  // lib.optionalAttrs fullstack {
    backend =
      pkgs.runCommand "${name}-backend-check"
        {
          nativeBuildInputs = [
            backend.devVenv
            ruff
          ];
        }
        ''
          cp -r ${backend.checkSrc} src
          chmod -R u+w src
          cd src/backend
          export HOME=$TMPDIR DATA_DIR=$TMPDIR/data
          # The sandbox has no network, but code that builds HTTP clients at startup needs a CA file.
          export SSL_CERT_FILE=${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt
          ruff check --no-cache .
          ruff format --no-cache --check .
          python -m pytest -q -p no:cacheprovider
          touch $out
        '';
  }
  // local.checks;

  apps.${system} = {
    load = app load;
    icons = app icons;
    dep-guard = app depGuard;
    freeze-pins = app freezePins;
    biome = app biome;
    ruff = app ruff;
  }
  // lib.optionalAttrs fullstack { gen-api = app genApi; };

  devShells.${system}.default = pkgs.mkShell {
    packages = [
      nodejs
      biome
      ruff
      pkgs.git
      pkgs.osv-scanner
    ]
    ++ lib.optionals fullstack [
      python
      pkgs.uv
    ]
    ++ local.devPackages;
    env =
      lib.optionalAttrs fullstack {
        UV_PYTHON = python.interpreter;
        UV_PYTHON_DOWNLOADS = "never";
        UV_NO_MANAGED_PYTHON = "1";
      }
      // local.devEnv;
    shellHook = ''
      # Local gates before anything reaches GitHub (.githooks: dep-guard and lint on commit,
      # nix flake check on push).
      if [ -d .githooks ] && [ "$(git config --get core.hooksPath)" != .githooks ]; then
        git config core.hooksPath .githooks
      fi
      # The five-day freeze for every npm command in this shell (security fixes: app-update,
      # or `npm_config_before= npm audit fix`). uv reads it from backend/pyproject.toml.
      export npm_config_before="$(date -u -d '5 days ago' +%FT%TZ)"
      ${lib.optionalString fullstack ''
        if [ -f backend/uv.lock ]; then
          (cd backend && uv sync --frozen --quiet) && export PATH="$PWD/backend/.venv/bin:$PATH"
        fi
      ''}
      ${lib.getExe npmSync} frontend .
      ${local.devShellHook}
    '';
  };

  formatter.${system} = pkgs.nixfmt;
}
