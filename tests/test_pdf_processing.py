import base64
import io
import json
import unittest
import zlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)

import config
import core
import main


def _blank_pdf(password=None):
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    if password is not None:
        writer.encrypt(user_password=password, owner_password="owner")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _scanned_pdf():
    image_buffer = io.BytesIO()
    Image.new("RGB", (48, 32), "white").save(image_buffer, format="JPEG")
    jpeg_bytes = image_buffer.getvalue()
    image = Image.open(io.BytesIO(jpeg_bytes))
    pixels = zlib.compress(image.tobytes())

    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    image_stream = DecodedStreamObject()
    image_stream.set_data(pixels)
    image_stream.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(image.width),
        NameObject("/Height"): NumberObject(image.height),
        NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
        NameObject("/BitsPerComponent"): NumberObject(8),
        NameObject("/Filter"): NameObject("/FlateDecode"),
    })
    image_ref = writer._add_object(image_stream)
    xobjects = DictionaryObject({NameObject("/Im0"): image_ref})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): xobjects,
    })
    content_stream = DecodedStreamObject()
    content_stream.set_data(b"q 48 0 0 32 0 0 cm /Im0 Do Q")
    page[NameObject("/Contents")] = writer._add_object(content_stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _text_pdf():
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    content_stream = DecodedStreamObject()
    content_stream.set_data(
        b"BT /F1 12 Tf 20 160 Td (A factual statement in a PDF text layer.) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(content_stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class PdfUploadProcessingTests(unittest.TestCase):
    def test_extracts_text_from_a_real_pdf_text_layer(self):
        parts, extracted = main.process_uploaded_file(
            "text-layer.pdf", _text_pdf(), "application/pdf"
        )
        self.assertIn("[Trang 1]", parts[0]["text"])
        self.assertIn("A factual statement in a PDF text layer.", extracted)

    def test_extracts_pdf_text_with_page_markers_for_pdf_mime_variants(self):
        reader = SimpleNamespace(
            is_encrypted=False,
            pages=[
                SimpleNamespace(extract_text=lambda: "First page claim", images=[]),
                SimpleNamespace(extract_text=lambda: "Second page claim", images=[]),
            ],
        )
        with patch("pypdf.PdfReader", return_value=reader):
            parts, extracted = main.process_uploaded_file(
                "report.pdf", b"pdf bytes", "application/x-pdf"
            )

        text = parts[0]["text"]
        self.assertIn("[Trang 1]\nFirst page claim", text)
        self.assertIn("[Trang 2]\nSecond page claim", text)
        self.assertIn("[Trang 1]", extracted)

    def test_pdf_extension_with_octet_stream_mime_is_processed(self):
        reader = SimpleNamespace(
            is_encrypted=False,
            pages=[SimpleNamespace(extract_text=lambda: "A" * 100, images=[])],
        )
        with patch("pypdf.PdfReader", return_value=reader):
            parts, _ = main.process_uploaded_file(
                "report.pdf", b"pdf bytes", "application/octet-stream"
            )
        self.assertIn("A" * 100, parts[0]["text"])

    def test_pdf_mime_is_honored_even_when_filename_extension_differs(self):
        reader = SimpleNamespace(
            is_encrypted=False,
            pages=[SimpleNamespace(extract_text=lambda: "B" * 100, images=[])],
        )
        with patch("pypdf.PdfReader", return_value=reader):
            parts, _ = main.process_uploaded_file(
                "report.bin", b"pdf bytes", "application/pdf"
            )
        self.assertIn("B" * 100, parts[0]["text"])

    def test_scan_page_image_is_normalized_to_a_valid_jpeg_for_vision(self):
        parts, extracted = main.process_uploaded_file(
            "scan.pdf", _scanned_pdf(), "application/pdf"
        )
        images = [part for part in parts if part.get("type") == "image_url"]

        self.assertEqual(len(images), 1)
        self.assertIn("Gemma Vision", "\n".join(
            part.get("text", "") for part in parts if part.get("type") == "text"
        ))
        data_url = images[0]["image_url"]["url"]
        self.assertTrue(data_url.startswith("data:image/jpeg;base64,"))
        image_bytes = base64.b64decode(data_url.split(",", 1)[1])
        with Image.open(io.BytesIO(image_bytes)) as image:
            self.assertEqual(image.format, "JPEG")
            image.verify()
        self.assertIn("1 ảnh trang", extracted)

    def test_empty_password_encrypted_pdf_is_processed(self):
        parts, _ = main.process_uploaded_file(
            "empty-password.pdf", _blank_pdf(""), "application/pdf"
        )
        self.assertNotIn("được bảo vệ bằng mật khẩu", parts[0]["text"].lower())

    def test_password_protected_pdf_returns_a_clear_vietnamese_notice(self):
        parts, extracted = main.process_uploaded_file(
            "locked.pdf", _blank_pdf("secret"), "application/pdf"
        )
        self.assertIn("được bảo vệ bằng mật khẩu", parts[0]["text"].lower())
        self.assertIn("bản pdf đã mở khóa", extracted.lower())

    def test_scan_without_text_or_extractable_images_reports_limitation(self):
        parts, extracted = main.process_uploaded_file(
            "blank.pdf", _blank_pdf(), "application/pdf"
        )
        self.assertIn("không trích xuất được text hoặc ảnh", extracted.lower())
        self.assertIn("cần ocr", "\n".join(
            part.get("text", "") for part in parts
        ).lower())


class PdfPlanningFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_short_document_prompt_is_allowed_without_generic_agent_query(self):
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps({
                "decision": "allow",
                "is_checkable": True,
                "agent_query": "",
                "atomic_claims": [],
                "is_time_sensitive": False,
            })
        ))])
        completion = AsyncMock(return_value=response)

        with patch.object(
            core, "_create_openrouter_completion_with_reasoning_fallback",
            new=completion,
        ):
            plan = await core.gatekeeper_and_planning(
                client=object(),
                model_name=config.DEFAULT_MODEL,
                user_content=[{
                    "type": "text",
                    "text": "--- NỘI DUNG TỆP PDF (report.pdf) ---\n[Trang 1]\nNội dung",
                }],
                request_text="kiểm tra file này",
                media_meta=[{"type": "document", "filename": "report.pdf"}],
            )

        self.assertEqual(plan["decision"], "allow")
        self.assertTrue(plan["is_checkable"])
        self.assertEqual(plan["agent_query"], "")

    async def test_ai_engine_synthesizes_document_without_missing_query_error(self):
        normalized = {
            "contents": [{
                "type": "text",
                "text": "--- NỘI DUNG TỆP PDF (report.pdf) ---\n[Trang 1]\nTuyên bố cần tóm tắt\n--- KẾT THÚC TỆP PDF ---",
            }],
            "documents": [{
                "title": "report.pdf",
                "content": "[Trang 1]\nTuyên bố cần tóm tắt",
            }],
            "urls": [],
            "media_meta": [{"type": "document", "filename": "report.pdf"}],
        }
        plan = {
            "decision": "allow",
            "is_checkable": True,
            "agent_query": "",
            "atomic_claims": [],
            "is_time_sensitive": False,
        }
        report_messages = []

        async def report_stream(_client, _model, messages, **_kwargs):
            report_messages.extend(messages)
            delta = SimpleNamespace(content=(
                "---THINKING_END---\n# 🛡️ BÁO CÁO KIỂM DUYỆT THÔNG TIN\n"
                "Tóm tắt nội dung trong tài liệu.\n"
                "> - **Thang điểm độ tin cậy:** ⭐ **7/10**\n"
            ))
            yield SimpleNamespace(choices=[SimpleNamespace(delta=delta)])

        with (
            patch.object(core, "create_openrouter_client", return_value=object()),
            patch.object(core, "normalize_input_data", new=AsyncMock(return_value=normalized)),
            patch.object(core, "gatekeeper_and_planning", new=AsyncMock(return_value=plan)),
            patch.object(core, "_legacy_completion_stream_retry", new=report_stream),
        ):
            output = "".join([
                chunk async for chunk in core.ai_engine(
                    contents=normalized["contents"],
                    raw_prompt="tóm tắt tài liệu này",
                    media_meta=normalized["media_meta"],
                    user_settings={"api_key": "test-key", "exa_api_key": ""},
                )
            ])

        self.assertNotIn("thiếu agent_query", output)
        self.assertNotIn("Không thể lập kế hoạch", output)
        self.assertIn("Tóm tắt nội dung trong tài liệu", output)
        user_text = "\n".join(
            item.get("text", "")
            for item in report_messages[1]["content"]
            if isinstance(item, dict) and item.get("type") == "text"
        )
        self.assertIn("[Trang 1]", user_text)
        self.assertIn(
            "đọc tài liệu trực tiếp",
            report_messages[0]["content"].casefold(),
        )
