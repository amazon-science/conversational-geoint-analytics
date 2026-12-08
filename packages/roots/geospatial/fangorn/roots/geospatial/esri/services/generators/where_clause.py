from typing import Any

from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.esri.models.discovery import (
    DomainType,
    FieldDefinition,
    FieldType,
    LayerInfo,
    ServiceMetadata,
)


class WhereClauseParameterGenerator:
    """
    Generates where clause parameters based on field schema analysis.

    Analyzes field schemas to create specific where clause examples,
    generates field-specific query patterns and valid value lists,
    includes domain values and data type constraints in parameter descriptions.
    """

    def __init__(self):
        pass

    def generate_where_clause_parameters(
        self, metadata: ServiceMetadata
    ) -> dict[str, Any]:
        """
        Generate where clause parameters from service metadata.

        Args:
            metadata: Complete service metadata

        Returns:
            Where clause parameters dictionary
        """
        try:
            description = self._generate_where_clause_description(metadata)

            return {
                "where_clause": {
                    "description": description,
                    "type": "string",
                    "default": "1=1",
                }
            }

        except Exception as e:
            logger.warning(
                f"Error generating where clause parameters for {metadata.service_info.name}: {e}"
            )
            return {
                "where_clause": {
                    "description": "SQL WHERE clause to filter results (e.g., \"FIELD_NAME = 'value'\")",
                    "type": "string",
                    "default": "1=1",
                }
            }

    def _generate_where_clause_description(self, metadata: ServiceMetadata) -> str:
        """Generate comprehensive where clause description with field examples."""
        description_parts = []

        description_parts.append(
            "SQL WHERE clause to filter query results. Use standard SQL syntax to filter features based on attribute values."
        )

        if metadata.layers:
            # Authoritative, complete field roster. The example block below is
            # capped at a few fields per layer, which previously left callers to
            # guess names for fields that exist but weren't shown (e.g. querying
            # "magnitude" when the field is "mag", or "updated_date" for
            # "eventTime") — producing ArcGIS "Invalid field" 400s. Listing every
            # discovered field name up front, with an explicit constraint, stops
            # that guessing.
            field_roster = self._generate_field_roster(metadata.layers)
            if field_roster:
                description_parts.append(
                    "\n\nValid field names (use these EXACT names — do not invent "
                    f"or pluralize; queries on any other field fail):\n{field_roster}"
                )

            field_examples = self._generate_field_examples(metadata.layers)
            if field_examples:
                description_parts.append(f"\n\nExample Queries:\n{field_examples}")

        syntax_examples = self._generate_syntax_examples()
        description_parts.append(f"\n\nGeneral Syntax Examples:\n{syntax_examples}")

        notes = self._generate_usage_notes()
        description_parts.append(f"\n\nUsage Notes:\n{notes}")

        return "".join(description_parts)

    def _generate_field_roster(self, layers: list[LayerInfo]) -> str | None:
        """List every discovered field name (with type) per layer.

        Unlike the example block, this is not truncated — the LLM needs the
        complete vocabulary to avoid hallucinating field names that don't exist
        on the layer.
        """
        roster_parts = []
        for layer in layers:
            if not layer.fields:
                continue
            names = [
                f"{field.name} ({field.type.value})"
                if hasattr(field.type, "value")
                else f"{field.name} ({field.type})"
                for field in layer.fields
            ]
            if not names:
                continue
            if len(layers) > 1:
                roster_parts.append(
                    f"Layer {layer.id} ({layer.name}): {', '.join(names)}"
                )
            else:
                roster_parts.append(", ".join(names))

        return "\n".join(roster_parts) if roster_parts else None

    def _generate_field_examples(self, layers: list[LayerInfo]) -> str | None:
        """Generate field-specific query examples from layer information."""
        if not layers:
            return None

        field_examples = []
        processed_fields = set()

        for layer in layers:
            if not layer.fields:
                continue

            layer_examples = []

            for field in layer.fields:
                if field.name.upper() in processed_fields:
                    continue

                processed_fields.add(field.name.upper())

                field_example = self._generate_field_example(field, layer.name)
                if field_example:
                    layer_examples.append(field_example)

                if len(layer_examples) >= 3:
                    break

            if layer_examples:
                if len(layers) > 1:
                    field_examples.append(f"\n{layer.name} (Layer {layer.id}):")
                field_examples.extend([f"  {example}" for example in layer_examples])

            if len(field_examples) >= 15:
                break

        return "\n".join(field_examples) if field_examples else None

    def _generate_field_example(
        self, field: FieldDefinition, _layer_name: str
    ) -> str | None:
        """Generate query example for a specific field."""
        field_name = field.name
        alias = field.alias or field.name

        examples = []

        if field.domain:
            domain_examples = self._generate_domain_examples(field)
            if domain_examples:
                examples.extend(domain_examples)

        if not examples:
            type_examples = self._generate_type_specific_examples(field)
            examples.extend(type_examples)

        if not examples:
            return None

        example_text = f"- {field_name}"
        if alias != field_name:
            example_text += f" ({alias})"

        example_text += f": {', '.join(examples[:2])}"

        return example_text

    def _generate_domain_examples(self, field: FieldDefinition) -> list[str]:
        """Generate examples based on field domain values."""
        if not field.domain:
            return []

        examples = []
        field_name = field.name

        if field.domain.type == DomainType.CODED_VALUE and field.domain.coded_values:
            for coded_value in field.domain.coded_values[:3]:
                if isinstance(coded_value.code, str):
                    examples.append(f"{field_name} = '{coded_value.code}'")
                else:
                    examples.append(f"{field_name} = {coded_value.code}")

        elif field.domain.type == DomainType.RANGE and field.domain.range_values:
            min_val = field.domain.range_values.min_value
            max_val = field.domain.range_values.max_value

            examples.append(f"{field_name} >= {min_val}")
            examples.append(f"{field_name} <= {max_val}")

            if min_val != max_val:
                examples.append(f"{field_name} BETWEEN {min_val} AND {max_val}")

        return examples

    def _generate_type_specific_examples(self, field: FieldDefinition) -> list[str]:
        """Generate examples based on field type."""
        field_name = field.name
        field_type = field.type
        examples = []

        if field_type == FieldType.STRING:
            examples.extend([
                f"{field_name} = 'example_value'",
                f"{field_name} LIKE '%partial%'",
            ])

        elif field_type in [FieldType.INTEGER, FieldType.SMALL_INTEGER]:
            examples.extend([f"{field_name} = 100", f"{field_name} > 50"])

        elif field_type in [FieldType.DOUBLE, FieldType.SINGLE]:
            examples.extend([
                f"{field_name} = 123.45",
                f"{field_name} BETWEEN 0.0 AND 100.0",
            ])

        elif field_type == FieldType.DATE:
            examples.extend([
                f"{field_name} = DATE '2024-01-01'",
                f"{field_name} >= DATE '2024-01-01'",
            ])

        elif field_type == FieldType.OID:
            examples.extend([f"{field_name} = 1", f"{field_name} IN (1, 2, 3)"])

        else:
            examples.extend([f"{field_name} IS NOT NULL", f"{field_name} = 'value'"])

        return examples

    def _generate_syntax_examples(self) -> str:
        """Generate general SQL syntax examples."""
        examples = [
            "- Basic equality: FIELD_NAME = 'value'",
            "- Numeric comparison: NUMERIC_FIELD > 100",
            "- Text pattern matching: TEXT_FIELD LIKE '%pattern%'",
            "- Multiple conditions: FIELD1 = 'value' AND FIELD2 > 50",
            "- Value lists: FIELD_NAME IN ('value1', 'value2', 'value3')",
            "- Date queries: DATE_FIELD >= DATE '2024-01-01'",
            "- Null checks: FIELD_NAME IS NOT NULL",
            "- Range queries: NUMERIC_FIELD BETWEEN 10 AND 100",
        ]

        return "\n".join(examples)

    def _generate_usage_notes(self) -> str:
        """Generate usage notes and best practices."""
        notes = [
            "- Use single quotes for string values: 'text_value'",
            "- Field names are case-sensitive",
            "- Use 1=1 to return all features (no filtering)",
            "- Use 1=0 to return no features",
            "- Combine conditions with AND, OR, NOT operators",
            "- Use parentheses to group complex conditions",
            "- Date format: DATE 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM:SS'",
            "- For better performance, filter on indexed fields when possible",
        ]

        return "\n".join(notes)
