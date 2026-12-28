"""
Kiểm chữ ký số XMLDSig trên hóa đơn điện tử: nội dung có bị sửa sau khi ký không.

CHỈ trả lời "nội dung còn nguyên như lúc ký". KHÔNG xác minh chứng thư số do nhà cung cấp hợp pháp cấp,
nên một file tự tạo rồi tự ký vẫn "còn nguyên". Vì vậy app không được nói "hóa đơn thật".
"""
import base64
import copy
import hashlib
import hmac
import re
from typing import Any, Dict, List, Optional

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from lxml import etree

DS = "{http://www.w3.org/2000/09/xmldsig#}"
_C14N = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
_C14N11 = "http://www.w3.org/2006/12/xml-c14n11"
_EXC = "http://www.w3.org/2001/10/xml-exc-c14n#"
_CANON = {f"{base}{suffix}": (base == _EXC, bool(suffix)) for base in (_C14N, _C14N11) for suffix in ("", "#WithComments")}
_CANON.update({_EXC: (True, False), _EXC + "WithComments": (True, True)})
_ENVELOPED = "http://www.w3.org/2000/09/xmldsig#enveloped-signature"
_DIGEST = {
    "http://www.w3.org/2000/09/xmldsig#sha1": "sha1",
    "http://www.w3.org/2001/04/xmlenc#sha256": "sha256",
    "http://www.w3.org/2001/04/xmldsig-more#sha384": "sha384",
    "http://www.w3.org/2001/04/xmlenc#sha512": "sha512",
}
_SIGN = {
    "http://www.w3.org/2000/09/xmldsig#rsa-sha1": hashes.SHA1,
    "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256": hashes.SHA256,
    "http://www.w3.org/2001/04/xmldsig-more#rsa-sha384": hashes.SHA384,
    "http://www.w3.org/2001/04/xmldsig-more#rsa-sha512": hashes.SHA512,
}


class Unsupported(Exception):
    """Kiểu ký chưa hỗ trợ: báo "chưa kiểm được", không được coi là sai."""


def _b64(text: Optional[str]) -> bytes:
    return base64.b64decode("".join((text or "").split()))


def _canonical(node, algorithm: str, prefixes: Optional[List[str]] = None) -> bytes:
    if algorithm not in _CANON:
        raise Unsupported("chuẩn hóa")
    exclusive, comments = _CANON[algorithm]
    if node.getparent() is not None:
        # lxml chuẩn hóa thẳng một nhánh con sẽ chèn xmlns="" thừa, làm chữ ký đúng thành sai.
        # Ghi nhánh ra (kèm namespace của thẻ cha) rồi đọc lại thành tài liệu riêng thì đúng chuẩn.
        node = etree.fromstring(etree.tostring(node, with_tail=False),
                                etree.XMLParser(resolve_entities=False, no_network=True))
    return etree.tostring(node, method="c14n", exclusive=exclusive, with_comments=comments,
                          inclusive_ns_prefixes=(prefixes or None) if exclusive else None)


def _algorithm(node) -> str:
    return node.get("Algorithm", "") if node is not None else ""


def _find_target(root, uri: str):
    if uri == "":
        return root
    if not uri.startswith("#"):
        raise Unsupported("tham chiếu ngoài")
    hits = [e for e in root.iter(etree.Element) if uri[1:] in (e.get("Id"), e.get("ID"), e.get("id"))]
    if len(hits) != 1:
        raise ValueError("tham chiếu không rõ")
    return hits[0]


def _without_signature(target, signature):
    """Bản sao của target đã bỏ đúng chữ ký đang xét, giữ khai báo namespace của các thẻ cha."""
    path = []
    node = signature
    while node is not None and node is not target:
        parent = node.getparent()
        if parent is None:
            return target                     # chữ ký nằm ngoài phần được ký
        path.append(parent.index(node))
        node = parent
    tree = copy.deepcopy(target.getroottree())
    clone = tree.getroot()
    steps = []
    node = target
    while node.getparent() is not None:
        steps.append(node.getparent().index(node))
        node = node.getparent()
    for i in reversed(steps):
        clone = clone[i]
    victim = clone
    for i in reversed(path):
        victim = victim[i]
    parent, tail = victim.getparent(), victim.tail or ""
    prev = victim.getprevious()
    if prev is not None:
        prev.tail = (prev.tail or "") + tail
    else:
        parent.text = (parent.text or "") + tail
    parent.remove(victim)
    return clone


def _reference_ok(root, signature, ref) -> Any:
    target = _find_target(root, ref.get("URI", ""))
    node, canon, prefixes = target, _C14N, None
    for t in ref.iterfind(f"{DS}Transforms/{DS}Transform"):
        name = _algorithm(t)
        if name == _ENVELOPED:
            node = _without_signature(target, signature)
        elif name in _CANON:
            canon = name
            inc = next((c for c in t if etree.QName(c).localname == "InclusiveNamespaces"), None)
            prefixes = (inc.get("PrefixList") or "").split() if inc is not None else None
        else:
            raise Unsupported("phép biến đổi")
    digest = _DIGEST.get(_algorithm(ref.find(f"{DS}DigestMethod")))
    if not digest:
        raise Unsupported("hàm băm")
    got = hashlib.new(digest, _canonical(node, canon, prefixes)).digest()
    return target, hmac.compare_digest(got, _b64(ref.findtext(f"{DS}DigestValue")))


def _subject(cert: x509.Certificate) -> Dict[str, Optional[str]]:
    name = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
    tax = re.search(r"MST[:\s]*([0-9]{10}(?:-?[0-9]{3})?|[0-9]{12})\b", cert.subject.rfc4514_string())
    return {"signer": str(name[0].value) if name else None, "tax_code": tax.group(1) if tax else None}


def verify(root, signature, must_cover) -> Dict[str, Any]:
    """
    status: valid | tampered | unsupported | not_covering (chữ ký đúng nhưng không ký lên phần dữ liệu hóa đơn).
    """
    out: Dict[str, Any] = {"status": "unsupported", "signer": None, "tax_code": None,
                           "not_before": None, "not_after": None}
    try:
        info = signature.find(f"{DS}SignedInfo")
        cert_text = signature.findtext(f".//{DS}X509Certificate")
        if info is None or not cert_text:
            return out
        cert = x509.load_der_x509_certificate(_b64(cert_text))
        out.update(_subject(cert), not_before=cert.not_valid_before_utc.replace(tzinfo=None),
                   not_after=cert.not_valid_after_utc.replace(tzinfo=None))
        method = _SIGN.get(_algorithm(info.find(f"{DS}SignatureMethod")))
        key = cert.public_key()
        if method is None or not isinstance(key, rsa.RSAPublicKey):
            return out

        canon = info.find(f"{DS}CanonicalizationMethod")
        inc = next((c for c in canon if etree.QName(c).localname == "InclusiveNamespaces"), None) if canon is not None else None
        prefixes = (inc.get("PrefixList") or "").split() if inc is not None else None
        try:
            key.verify(_b64(signature.findtext(f"{DS}SignatureValue")),
                       _canonical(info, _algorithm(canon), prefixes), padding.PKCS1v15(), method())
        except InvalidSignature:
            out["status"] = "tampered"
            return out

        refs = info.findall(f"{DS}Reference")
        checked = [_reference_ok(root, signature, r) for r in refs]
        if not checked:
            return out
        if not all(ok for _, ok in checked):
            out["status"] = "tampered"
            return out
        parents = [must_cover, *must_cover.iterancestors()]
        out["status"] = "valid" if any(t in parents for t, _ in checked) else "not_covering"
    except (Unsupported, ValueError, TypeError, etree.LxmlError):
        out["status"] = "unsupported"
    return out
