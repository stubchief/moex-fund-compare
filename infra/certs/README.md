# Russian Trusted CA certificates

`iss.moex.com` and `www.cbr.ru` present certificates issued by the Ministry of Digital
Development (Russian Trusted Sub CA). The root of that chain is not part of the public CA
bundles shipped with Python / Debian, so the Airflow image needs it.

Put the two public certificates in this directory:

- Russian Trusted Root CA
- Russian Trusted Sub CA

Any of these file names/formats works: `.cer`, `.crt` or `.pem`, binary (DER) or text (PEM).
For example `Russian_Trusted_Root_CA.cer` and `Russian_Trusted_Sub_CA.cer` from the official
archive, or `russian_trusted_root_ca_pem.crt` and `russian_trusted_sub_ca_pem.crt`.
Download them from <https://www.gosuslugi.ru/crt> in your browser (check that the address
is on `gosuslugi.ru`). They are public certificates, safe to commit.

`infra/Dockerfile.airflow` runs `infra/install-certs.sh`, which converts every certificate
here to PEM, installs it with `update-ca-certificates` and points `requests` at the system
bundle. The build fails with a clear message if the directory has no valid certificate.

Inspect a file (works for both DER and PEM):

```bash
openssl x509 -in Russian_Trusted_Root_CA.cer -inform DER -noout -subject -issuer -dates
# if that reports an error, the file is PEM: drop `-inform DER`
```
