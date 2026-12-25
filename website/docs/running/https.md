# HTTPS

Out of the box, Cerebrum answers on the server only, at
`http://localhost:7811`. To use it from your phone or another computer, give
it an HTTPS address. HTTPS keeps your password and API tokens private on the
network, and phones need a **trusted** certificate to install the app and keep
it working offline.

Most people should use **Tailscale serve**. Choose another option if you
already have a domain and a reverse proxy.

| Option | Trusted by phones | Needs |
|---|---|---|
| [Tailscale serve](#tailscale-serve) | Yes | A Tailscale account |
| [Tailscale certificate on the built-in HTTPS port](#tailscale-certificate-on-the-built-in-https-port) | Yes | A Tailscale account, a monthly renewal |
| [Reverse proxy with a domain](#reverse-proxy-with-a-domain) | Yes | A domain, a proxy such as Caddy |
| [Built-in self-signed certificate](#built-in-self-signed-certificate) | No | Nothing |

Sign-in with an [identity provider](identity-provider.md) works with all of
them; on the self-signed certificate, only after accepting the browser's
warning.

## Tailscale serve

[Tailscale](https://tailscale.com) connects your devices in a private network,
your tailnet. `tailscale serve` publishes Cerebrum on the server's tailnet name
with a certificate Tailscale renews on its own. Only your tailnet's devices
can reach it, from anywhere.

1. Install Tailscale on the server and sign in (`sudo tailscale up`).
2. In the Tailscale admin console, under **DNS**, turn on **MagicDNS** and
   **HTTPS Certificates**.
3. Publish Cerebrum:

    ```sh
    sudo tailscale serve --bg 7811
    ```

    Use your `CEREBRUM_PORT` if you changed it. Tailscale prints the address,
    `https://<machine>.<tailnet>.ts.net/`.

4. In `.env`, set `CEREBRUM_TRUSTED_PROXIES=172.16.0.0/12` and run
   `docker compose up -d`. Cerebrum then knows your devices apart, so wrong
   passwords on one don't make the others wait; see
   [Limits on requests](security.md#limits-on-requests).
5. Install Tailscale on your phone and other devices, signed in to the same
   account.

Keep `CEREBRUM_BIND_ADDRESS=127.0.0.1`: Tailscale reaches Cerebrum on the
server itself, so no port needs to be open to your network. To stop
publishing, run `sudo tailscale serve reset`.

## Tailscale certificate on the built-in HTTPS port

Cerebrum's web server also listens for HTTPS, on `CEREBRUM_HTTPS_PORT` (7812).
You can give it a Tailscale certificate instead of its self-signed one.

1. Set up Tailscale with **MagicDNS** and **HTTPS Certificates**, as above.
2. Let your user run `tailscale` commands without `sudo`, including fetching
   certificates, once:

    ```sh
    sudo tailscale set --operator=$USER
    ```

3. Fetch a certificate for the server's tailnet name. `tailscale cert` with no
   name prints the name to use.

    ```sh
    tailscale cert <machine>.<tailnet>.ts.net
    ```

4. Copy it into Cerebrum and restart the web server, in the install folder:

    ```sh
    docker compose cp <machine>.<tailnet>.ts.net.crt frontend:/etc/nginx/certs/cerebrum.crt
    docker compose cp <machine>.<tailnet>.ts.net.key frontend:/etc/nginx/certs/cerebrum.key
    docker compose restart frontend
    ```

5. Let other devices reach the port: set `CEREBRUM_BIND_ADDRESS=0.0.0.0` in
   `.env` and run `docker compose up -d`.

Open `https://<machine>.<tailnet>.ts.net:7812` from any tailnet device.

Tailscale certificates last 90 days. Repeat steps 3 and 4 to renew; a monthly
cron job is enough, and thanks to step 2 it doesn't need root.

!!! warning
    With `0.0.0.0`, the ports are open on every network the server is on, not
    just the tailnet. Bind to the server's tailnet address instead (shown by
    `tailscale ip -4`) to keep them on the tailnet only. If Cerebrum isn't
    running after a reboot, Docker started before Tailscale had its address:
    run `docker compose up -d`.

## Reverse proxy with a domain

If you have a domain, put a reverse proxy such as Caddy or nginx in front of
Cerebrum, with a certificate from Let's Encrypt. Point it at
`http://127.0.0.1:7811` on the server. For example, with Caddy:

```caddy
notes.example.com {
    reverse_proxy 127.0.0.1:7811
}
```

This needs the domain to point at your server and, for Let's Encrypt, the
proxy to be reachable from the internet or to use a DNS challenge.

Caddy tells Cerebrum on its own that the request came over HTTPS, and from whom.
With nginx, add both:

```nginx
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header X-Forwarded-For $remote_addr;
```

Without the first, sign-in with an identity provider sends an `http://` return
address and the provider refuses it, and the session cookie isn't marked as
HTTPS-only. Without the second, anyone can claim to be at another address.

Also set `CEREBRUM_TRUSTED_PROXIES` in `.env` (usually `172.16.0.0/12`), so one
person's wrong passwords don't make everyone wait; see
[Limits on requests](security.md#limits-on-requests).

!!! warning
    If the proxy is reachable from the internet, so is Cerebrum: its sign-in
    page, registration and MCP endpoint. To keep it private, allow only your
    network or VPN at the proxy, and use a DNS challenge so nothing has to
    listen publicly.

## Built-in self-signed certificate

Cerebrum makes a self-signed certificate on its first start, so
`https://localhost:7812` works on the server out of the box. Browsers warn
that it isn't trusted.

To use it from other devices on your network, set these **before the first
start**, since the certificate is made once:

```sh
CEREBRUM_BIND_ADDRESS=0.0.0.0
CEREBRUM_TLS_SAN=IP:192.0.2.10    # the server's address on your network
```

Then open `https://192.0.2.10:7812` and accept the warning once. This is
enough for offline use in a desktop browser, but **not** for installing the
phone app, which needs a trusted certificate.

To make a new certificate later, for example for a new address, delete the
certificate volume and restart: `docker compose down`, then
`docker volume ls` to find the volume ending in `cerebrum_tls_certs`,
`docker volume rm` it, and `docker compose up -d`.

## The session cookie

A browser that signs in over HTTPS gets a session cookie it sends only over
HTTPS. A session that began over plain `http://` gets one the next time it is used
over HTTPS. Once nobody uses plain HTTP any more, set `AUTH_COOKIE_SECURE=true`:
signing in over plain HTTP then stops working, so no session is ever sent
unencrypted. See [Security](security.md).

## HTTPS only

`CEREBRUM_HSTS=true` tells browsers that come in over HTTPS to never use plain
HTTP for this address again, for a year. Turn it on only with a certificate the
browsers trust and that you keep renewing: with this on, a browser gives no way
past a certificate warning. Not for the self-signed certificate. It holds for the
name on every port, so other services on that name must have HTTPS too.
