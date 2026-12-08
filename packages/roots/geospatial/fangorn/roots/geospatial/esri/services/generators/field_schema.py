from typing import Any

from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.esri.models.discovery import (
    DomainInfo,
    DomainType,
    FieldDefinition,
    FieldType,
    LayerInfo,
)


class FieldSchemaGenerator:
    """
    Analyzes field schemas and domain information from Feature Service layers.

    Extracts detailed field information including names, types, aliases,
    and parses field domain information for coded values and ranges to create
    comprehensive field metadata for configuration generation.
    """

    def __init__(self):
        pass

    def analyze_field_schema(self, layer_info: LayerInfo) -> list[FieldDefinition]:
        """
        Analyze field schema for a layer and extract comprehensive field metadata.

        Args:
            layer_info: Layer information containing field definitions

        Returns:
            List of analyzed field definitions with enhanced metadata
        """
        try:
            analyzed_fields = []

            for field in layer_info.fields:
                analyzed_field = self._analyze_individual_field(field)
                analyzed_fields.append(analyzed_field)

            logger.debug(
                f"Analyzed {len(analyzed_fields)} fields for layer {layer_info.name}"
            )

            return analyzed_fields

        except Exception as e:
            logger.error(
                f"Error analyzing field schema for layer {layer_info.name}: {e}"
            )
            return layer_info.fields

    def _analyze_individual_field(self, field: FieldDefinition) -> FieldDefinition:
        """
        Analyze an individual field and enhance its metadata.

        Args:
            field: Original field definition

        Returns:
            Enhanced field definition with analyzed metadata
        """
        analyzed_field = FieldDefinition(
            name=field.name,
            type=field.type,
            alias=field.alias or field.name,
            length=field.length,
            nullable=field.nullable,
            editable=field.editable,
            domain=field.domain,
        )

        if field.domain:
            analyzed_field.domain = self._analyze_field_domain(field.domain)

        return analyzed_field

    def _analyze_field_domain(self, domain: DomainInfo) -> DomainInfo:
        """
        Analyze field domain information and extract coded values or ranges.

        Args:
            domain: Original domain information

        Returns:
            Enhanced domain information
        """
        if domain.type == DomainType.CODED_VALUE and domain.coded_values:
            sorted_coded_values = sorted(domain.coded_values, key=lambda cv: cv.code)

            return DomainInfo(
                type=domain.type,
                name=domain.name,
                codedValues=sorted_coded_values,
            )

        elif domain.type == DomainType.RANGE and domain.range_values:
            return DomainInfo(
                type=domain.type,
                name=domain.name,
                range_values=domain.range_values,
            )

        return domain

    def extract_field_constraints(self, field: FieldDefinition) -> dict[str, Any]:
        """
        Extract field constraints and validation rules.

        Args:
            field: Field definition to analyze

        Returns:
            Dictionary of field constraints and rules
        """
        constraints = {
            "nullable": field.nullable,
            "editable": field.editable,
            "type": field.type.value
            if isinstance(field.type, FieldType)
            else str(field.type),
        }

        if field.length and field.type == FieldType.STRING:
            constraints["max_length"] = field.length

        if field.domain:
            if (
                field.domain.type == DomainType.CODED_VALUE
                and field.domain.coded_values
            ):
                constraints["valid_values"] = [
                    cv.code for cv in field.domain.coded_values
                ]
                constraints["value_descriptions"] = {
                    cv.code: cv.name for cv in field.domain.coded_values
                }

            elif field.domain.type == DomainType.RANGE and field.domain.range_values:
                constraints["min_value"] = field.domain.range_values.min_value
                constraints["max_value"] = field.domain.range_values.max_value

        return constraints

    def generate_field_examples(self, field: FieldDefinition) -> list[str]:
        """
        Generate example values for a field based on its type and domain.

        Args:
            field: Field definition to generate examples for

        Returns:
            List of example values as strings
        """
        examples = []

        if field.domain and field.domain.coded_values:
            for cv in field.domain.coded_values[:3]:
                examples.append(str(cv.code))

        elif field.domain and field.domain.range_values:
            min_val = field.domain.range_values.min_value
            max_val = field.domain.range_values.max_value
            mid_val = (min_val + max_val) / 2

            examples.extend([str(min_val), str(mid_val), str(max_val)])

        else:
            if field.type == FieldType.STRING:
                examples = ["'example_text'", "'another_value'"]
            elif field.type in [FieldType.INTEGER, FieldType.SMALL_INTEGER]:
                examples = ["1", "100", "1000"]
            elif field.type in [FieldType.DOUBLE, FieldType.SINGLE]:
                examples = ["1.5", "100.0", "1000.25"]
            elif field.type == FieldType.DATE:
                examples = ["'2024-01-01'", "'2024-12-31'"]
            elif field.type == FieldType.OID:
                examples = ["1", "2", "3"]
            else:
                examples = ["'value'"]

        return examples[:3]
