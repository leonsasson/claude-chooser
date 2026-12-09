"""Persistent identity for local builds, without installing trusted roots."""
from pathlib import Path
import hashlib
import json
import os
import plistlib
import secrets
import shlex
import subprocess
import tempfile

SIGNING = Path.home() / '.local/share/claude-chooser-signing'


def run(*args):
    result = subprocess.run([str(arg) for arg in args], text=True, capture_output=True)
    if result.returncode:
        # Keychain command arguments contain a generated password: never log them.
        raise RuntimeError(f'{Path(args[0]).name} failed: {result.stderr.strip()}')
    return result.stdout


def identity():
    SIGNING.mkdir(parents=True, exist_ok=True, mode=0o700)
    SIGNING.chmod(0o700)
    manifest = SIGNING / 'identity.json'
    keychain = SIGNING / 'signing.keychain-db'
    password_file = SIGNING / 'keychain-password'
    if manifest.exists():
        saved = json.loads(manifest.read_text())
        if not keychain.exists() or not password_file.exists():
            raise RuntimeError('Restore the incomplete local signing identity rather than creating a new one.')
        run('/usr/bin/security', 'unlock-keychain', '-p', password_file.read_text().strip(), keychain)
        return keychain, saved['sha1']
    if keychain.exists() or password_file.exists():
        raise RuntimeError('Inspect the incomplete signing setup before replacing any keys.')
    password = secrets.token_urlsafe(40)
    descriptor = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        stream.write(password)
    run('/usr/bin/security', 'create-keychain', '-p', password, keychain)
    # This build-only keychain is explicitly selected, outside the normal search list.
    current = shlex.split(run('/usr/bin/security', 'list-keychains', '-d', 'user'))
    remaining = [item for item in current if Path(item) != keychain]
    if remaining != current:
        run('/usr/bin/security', 'list-keychains', '-d', 'user', '-s', *remaining)
    run('/usr/bin/security', 'set-keychain-settings', '-lut', '21600', keychain)
    run('/usr/bin/security', 'unlock-keychain', '-p', password, keychain)
    with tempfile.TemporaryDirectory(prefix='claude-chooser-sign-') as temporary:
        directory = Path(temporary)
        config = directory / 'certificate.cnf'
        config.write_text('''[req]
distinguished_name=subject
x509_extensions=signing
prompt=no
[subject]
CN=Claude Chooser Local Signing
[signing]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=critical,codeSigning
''')
        key = directory / 'private.pem'
        certificate = directory / 'certificate.pem'
        archive = directory / 'identity.p12'
        run('/usr/bin/openssl', 'req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes', '-sha256',
            '-days', '3650', '-config', config, '-keyout', key, '-out', certificate)
        key.chmod(0o600)
        run('/usr/bin/openssl', 'pkcs12', '-export', '-inkey', key, '-in', certificate,
            '-out', archive, '-passout', f'file:{password_file}')
        archive.chmod(0o600)
        run('/usr/bin/security', 'import', archive, '-k', keychain, '-P', password, '-T', '/usr/bin/codesign')
        der = directory / 'certificate.der'
        run('/usr/bin/openssl', 'x509', '-in', certificate, '-outform', 'DER', '-out', der)
        fingerprint = hashlib.sha1(der.read_bytes()).hexdigest().upper()
        (SIGNING / 'certificate.pem').write_bytes(certificate.read_bytes())
    keychain.chmod(0o600)
    manifest.write_text(json.dumps({'sha1': fingerprint, 'name': 'Claude Chooser Local Signing'}, indent=2))
    manifest.chmod(0o600)
    return keychain, fingerprint


def sign(app):
    app = Path(app)
    keychain, fingerprint = identity()
    bundle_id = plistlib.loads((app / 'Contents/Info.plist').read_bytes())['CFBundleIdentifier']
    requirement = f'designated => identifier "{bundle_id}" and certificate leaf = H"{fingerprint}"'
    # codesign resolves the certificate in --keychain, but Security's private-key
    # lookup also needs it in the search list for the duration of signing.
    current = shlex.split(run('/usr/bin/security', 'list-keychains', '-d', 'user'))
    added = str(keychain) not in current
    if added:
        run('/usr/bin/security', 'list-keychains', '-d', 'user', '-s', *current, keychain)
    try:
        run('/usr/bin/codesign', '--force', '--deep', '--sign', fingerprint, '--keychain', keychain,
            '--timestamp=none', '--requirements', '=' + requirement, app)
    finally:
        if added:
            latest = shlex.split(run('/usr/bin/security', 'list-keychains', '-d', 'user'))
            run('/usr/bin/security', 'list-keychains', '-d', 'user', '-s', *(item for item in latest if Path(item) != keychain))
    run('/usr/bin/codesign', '--verify', '--deep', '--strict', app)


if __name__ == '__main__':
    import sys
    sign(sys.argv[1])
