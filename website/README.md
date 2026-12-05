# Luma Assistant website preview

Serve this directory with a local static web server. The site includes product information, desktop screenshots, development setup links, release notes and privacy information for connected accounts. Production download files and hosting require release approval.

```sh
python -m http.server --bind 127.0.0.1 --directory website 8913
```

The planned hostname is `luma.sortexnetwork.com`. On 25 November 2026 its public DNS lookup returned NXDOMAIN, so TLS and hosting could not be verified. After the owner approves deployment, configure the hostname on the chosen host, verify HTTPS and security headers, and check the final privacy and OAuth information on that address. Only attach verified release artifacts and their checksums.
