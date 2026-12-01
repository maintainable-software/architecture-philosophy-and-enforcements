"""Validate the repository bundle and exercise the contract in a temporary fixture."""

import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest

import yaml


SCRIPT = Path(__file__).with_name("validate-docs.py")
SPEC = importlib.util.spec_from_file_location("validate_docs", SCRIPT)
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)

OVERVIEW_METADATA = {
    "type": "Overview",
    "title": "Docs Overview",
    "description": "Human entrypoint for the mental model.",
    "tags": ["docs", "overview"],
}
OVERVIEW_BODY = "# Docs Overview\n"

OVERVIEW_INDEX = """# Documents

- [Docs Overview](README.md) — Human entrypoint for the mental model.
  **Read when:** You need an overview.
  **Tags:** docs, overview
"""

PROCESS_ENTRY = """
- [Process](process/index.md) — Documentation process.
  **Read when:** You need process guidance.
  **Tags:** process
"""


def write_document(path, metadata, body):
    path.write_text(f"---\n{yaml.safe_dump(metadata, sort_keys=False)}---\n\n{body}")


class RepositoryBundleTests(unittest.TestCase):
    def test_repository_documentation_passes_validation(self):
        errors, _, _ = validator.validate(SCRIPT.parent.parent / "docs")
        self.assertEqual([], errors)


class DocumentationContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bundle = Path(temp.name) / "docs"
        self.readme = self.bundle / "README.md"
        self.index = self.bundle / "index.md"
        process = self.bundle / "process"
        process.mkdir(parents=True)
        write_document(self.readme, OVERVIEW_METADATA, OVERVIEW_BODY)
        write_document(self.index, {"okf_version": "0.2"}, OVERVIEW_INDEX + PROCESS_ENTRY)
        write_document(process / "README.md", OVERVIEW_METADATA, OVERVIEW_BODY)
        (process / "index.md").write_text(OVERVIEW_INDEX)

    def errors(self):
        return validator.validate(self.bundle)[0]

    def replace_in_index(self, original, replacement):
        contents = self.index.read_text()
        self.assertIn(original, contents)
        self.index.write_text(contents.replace(original, replacement, 1))

    def test_accepts_a_bundle_with_a_discovery_entry_for_its_child_area(self):
        self.assertEqual([], self.errors())

    def test_reports_malformed_yaml_in_a_concept(self):
        self.readme.write_text("---\ntype: [broken\n---\n# Broken\n")
        self.assertIn(f"{self.readme}: malformed YAML:", "\n".join(self.errors()))

    def test_rejects_an_empty_or_non_string_concept_type(self):
        for value in (None, "", "   ", 42):
            with self.subTest(value=value):
                write_document(self.readme, {**OVERVIEW_METADATA, "type": value}, OVERVIEW_BODY)
                self.assertIn(
                    f"{self.readme}: concept type must be a non-empty string", self.errors()
                )

    def test_rejects_a_concept_without_a_type(self):
        metadata = OVERVIEW_METADATA.copy()
        del metadata["type"]
        write_document(self.readme, metadata, OVERVIEW_BODY)
        self.assertIn(f"{self.readme}: concept type must be a non-empty string", self.errors())

    def test_requires_non_empty_strings_for_concept_titles_and_descriptions(self):
        for field, value in (("title", ""), ("description", 2)):
            with self.subTest(field=field, value=value):
                write_document(self.readme, {**OVERVIEW_METADATA, field: value}, OVERVIEW_BODY)
                self.assertIn(
                    f"{self.readme}: concept {field} must be a non-empty string", self.errors()
                )

    def test_rejects_invalid_concept_tags(self):
        for tags in ("docs", ["has space"], ["123"], []):
            with self.subTest(tags=tags):
                write_document(self.readme, {**OVERVIEW_METADATA, "tags": tags}, OVERVIEW_BODY)
                self.assertIn(
                    f"{self.readme}: concept tags must be a non-empty list of Obsidian-compatible strings",
                    self.errors(),
                )

    def test_rejects_frontmatter_on_a_nested_index(self):
        nested_index = self.bundle / "process/index.md"
        write_document(nested_index, {"okf_version": "0.2"}, OVERVIEW_INDEX)
        self.assertIn(f"{nested_index}: nested indexes must not have frontmatter", self.errors())

    def test_requires_only_the_supported_string_version_in_root_frontmatter(self):
        for metadata in (
            {"okf_version": "0.1"},
            {"okf_version": 0.2},
            {"okf_version": "0.2", "title": "Not a concept"},
        ):
            with self.subTest(metadata=metadata):
                write_document(self.index, metadata, OVERVIEW_INDEX + PROCESS_ENTRY)
                self.assertIn(
                    f'{self.index}: root frontmatter must contain only okf_version: "0.2"',
                    self.errors(),
                )

    def test_reports_the_missing_file_for_a_broken_navigation_link(self):
        self.replace_in_index("(process/index.md)", "(missing/index.md)")
        self.assertIn(f"{self.index}: missing local file target: missing/index.md", self.errors())

    def test_reports_description_drift_when_only_the_description_changes(self):
        self.replace_in_index("Human entrypoint for the mental model.", "Changed scope.")
        self.assertEqual([f"{self.index}: README.md: description projection drift"], self.errors())

    def test_reports_tag_drift_when_only_the_tags_change(self):
        self.replace_in_index("**Tags:** docs, overview", "**Tags:** changed")
        self.assertEqual([f"{self.index}: README.md: tags projection drift"], self.errors())

    def test_accepts_line_breaks_in_the_canonical_description(self):
        metadata = {
            **OVERVIEW_METADATA,
            "description": "Human\nentrypoint for the\nmental model.",
        }
        write_document(self.readme, metadata, OVERVIEW_BODY)
        self.assertEqual([], self.errors())

    def test_accepts_line_wrapping_in_the_index_description(self):
        self.replace_in_index(
            "Human entrypoint for the mental model.",
            "Human entrypoint for the mental\n  model.",
        )
        self.assertEqual([], self.errors())

    def test_accepts_markdown_emphasis_in_the_index_description(self):
        self.replace_in_index("Human entrypoint", "**Human** entrypoint")
        self.assertEqual([], self.errors())

    def test_accepts_the_same_tags_in_a_different_order(self):
        self.replace_in_index("**Tags:** docs, overview", "**Tags:** overview, docs")
        self.assertEqual([], self.errors())

    def test_accepts_extension_fields_in_concept_metadata(self):
        metadata = {**OVERVIEW_METADATA, "custom_extension": {"preserved": True}}
        write_document(self.readme, metadata, OVERVIEW_BODY)
        self.assertEqual([], self.errors())

    def test_reports_a_missing_read_when_label_in_a_discovery_entry(self):
        self.replace_in_index("**Read when:**", "**Missing label:**")
        self.assertIn(
            f"{self.index}: README.md: expected description, Read when, and Tags in the same list item",
            self.errors(),
        )

    def test_reports_a_concept_missing_from_its_containing_index(self):
        shutil.copy(self.readme, self.bundle / "extra.md")
        self.assertEqual([f"{self.index}: missing discovery entry for extra.md"], self.errors())

    def test_reports_a_child_area_missing_from_its_parent_index(self):
        shutil.copytree(self.bundle / "process", self.bundle / "another-area")
        self.assertEqual(
            [f"{self.index}: missing discovery entry for another-area/index.md"], self.errors()
        )

    def test_ignores_link_examples_inside_markdown_code(self):
        for example in (
            "`[Inline example](missing-inline.md)`",
            "```markdown\n[Fenced example](missing-fenced.md)\n```",
            "    [Indented example](missing-indented.md)",
        ):
            with self.subTest(example=example):
                write_document(self.readme, OVERVIEW_METADATA, example)
                self.assertEqual([], self.errors())

    def test_ignores_non_local_links(self):
        for link in (
            "[External](https://example.org/missing.md#anything)",
            "[Email](mailto:docs@example.org)",
        ):
            with self.subTest(link=link):
                write_document(self.readme, OVERVIEW_METADATA, link)
                self.assertEqual([], self.errors())

    def test_accepts_a_reference_link_to_a_heading_outside_the_bundle(self):
        (self.bundle.parent / "AGENTS.md").write_text("# Repository Instructions\n")
        link = "[Instructions][guide]\n\n[guide]: ../AGENTS.md#repository-instructions\n"
        write_document(self.readme, OVERVIEW_METADATA, link)
        self.assertEqual([], self.errors())

    def test_reports_the_missing_heading_in_a_link_to_an_existing_file(self):
        body = "# Docs Overview\n\n[Missing heading](README.md#no-such-heading)\n"
        write_document(self.readme, OVERVIEW_METADATA, body)
        self.assertEqual(
            [f"{self.readme}: missing heading fragment: README.md#no-such-heading"], self.errors()
        )

    def test_reports_a_missing_file_outside_the_bundle(self):
        link = "[Instructions][guide]\n\n[guide]: ../AGENTS.md#repository-instructions\n"
        write_document(self.readme, OVERVIEW_METADATA, link)
        self.assertEqual(
            [f"{self.readme}: missing local file target: ../AGENTS.md#repository-instructions"],
            self.errors(),
        )

    def test_reports_the_missing_target_of_a_reference_link(self):
        link = "[Broken reference][broken]\n\n[broken]: absent.md\n"
        write_document(self.readme, OVERVIEW_METADATA, link)
        self.assertEqual([f"{self.readme}: missing local file target: absent.md"], self.errors())


if __name__ == "__main__":
    unittest.main()
