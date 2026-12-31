"""JWT verification for the Agent Identity OIDC profiles used by the samples."""

from base64 import urlsafe_b64encode
from hashlib import sha256

import jwt


def pkce_challenge(verifier):
    return (
        urlsafe_b64encode(sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )


def userpool_signing_keys(jwks, *, kid=None):
    """Require usable RS256 signing keys, with an unambiguous match for a specified kid."""
    if not isinstance(jwks, dict) or not isinstance(jwks.get("keys"), list):
        raise ValueError("Invalid UserPool JWKS")
    if any(not isinstance(key, dict) for key in jwks["keys"]):
        raise ValueError("Invalid UserPool signing key")
    keys = [
        key
        for key in jwt.PyJWKSet.from_dict(jwks).keys
        if (kid is None or key.key_id == kid)
        and key.key_type == "RSA"
        and key.algorithm_name == "RS256"
        and key.public_key_use in (None, "sig")
    ]
    if kid is not None and len(keys) != 1:
        raise ValueError("Untrusted UserPool signing key")
    keys = [key for key in keys if key.key.key_size >= 2048]
    if not keys:
        raise ValueError("Untrusted UserPool signing key")
    return keys


def verify_userpool_jwt(token, issuer, client_id, jwks):
    """Validate RS256 claims with caller-approved issuer, audience and JWKS."""
    if not isinstance(token, str) or not 0 < len(token) <= 24_576:
        raise ValueError("Invalid UserPool token")
    header = jwt.get_unverified_header(token)
    kid = header.get("kid")
    if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
        raise ValueError("Untrusted UserPool token header")
    (key,) = userpool_signing_keys(jwks, kid=kid)
    required = ["iss", "aud", "exp", "sub"]
    claims = jwt.decode(
        token,
        key.key,
        algorithms=["RS256"],
        issuer=issuer,
        audience=client_id,
        options={"require": required},
    )
    audience = claims["aud"]
    if (
        "azp" in claims or isinstance(audience, list) and len(audience) > 1
    ) and claims.get("azp") != client_id:
        raise ValueError("Unexpected UserPool authorized party")
    if (
        not isinstance(claims["sub"], str)
        or not claims["sub"]
        or type(claims["exp"]) is not int
    ):
        raise ValueError("Invalid UserPool token claims")
    return claims
