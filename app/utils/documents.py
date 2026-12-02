"""Sending a private upload. The caller checks who may open it first."""

import os

from flask import abort, current_app, request, send_file

# Opened in the browser; any other type is downloaded, never rendered.
INLINE_DOCUMENT_TYPES = ('application/pdf', 'image/jpeg', 'image/png',
                         'image/webp', 'image/gif')


def send_private_document(att):
    """
    Send a RequestAttachment or an OrganizationRegistrationDocument.
    ?download=1 asks for a download instead of a view.
    """
    root = os.path.abspath(current_app.static_folder)
    path = os.path.abspath(os.path.join(root, att.file_url))
    if not path.startswith(root + os.sep) or not os.path.isfile(path):
        abort(404)
    mime = att.mime_type or 'application/octet-stream'
    if mime == 'image/jpg':             # how .jpg uploads are stored
        mime = 'image/jpeg'
    inline = mime in INLINE_DOCUMENT_TYPES and not request.args.get('download')
    resp = send_file(path, mimetype=mime, as_attachment=not inline,
                     download_name=att.original_name or os.path.basename(path),
                     max_age=0)
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp
