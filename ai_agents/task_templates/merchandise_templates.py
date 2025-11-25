"""
Task templates for Merchandise projects.

Includes templates for:
- Apparel (T-Shirts, Hats, Fleece/Outerwear, etc.)
- Promotional Items (Mugs, Pens, Bags, etc.)
- Signage
- Packaging
"""

MERCHANDISE_APPAREL_TEMPLATE = {
    "work_type": "Apparel (Merchandise)",
    "description": "Template for t-shirts, hats, fleece/outerwear, polos, and other apparel items",
    "main_tasks": [
        {
            "order": 1,
            "name": "Confirm Project Requirements",
            "description_template": """Verify all project requirements with client before proceeding:

**Quantity & Sizes:**
- Total quantity: {quantity} items
- Size breakdown: {sizes_breakdown}

**Product Details:**
- Item: {merch_item}
- Decoration method: {decoration_method}

**Delivery Details:**
- Ship to: {ship_to_name}
- Address: {ship_to_address}
- Delivery method: {delivery_method}
- Target deadline: {desired_due_date}

**Action Required:**
Confirm all details are accurate with client. Document any special requirements or preferences.""",
            "priority": 1,
            "depends_on_order": None,
            "dependent_status": None,
            "subtasks": [
                {
                    "name": "Verify quantity and size breakdown",
                    "description": "Confirm total quantity of {quantity} and verify size distribution: {sizes_breakdown}",
                    "priority": 1
                },
                {
                    "name": "Confirm decoration method and placement",
                    "description": "Verify {decoration_method} is suitable for {merch_item} and confirm decoration placement areas (front, back, sleeve, etc.)",
                    "priority": 1
                },
                {
                    "name": "Verify shipping details and timeline",
                    "description": "Confirm shipping to {ship_to_name} at {ship_to_address} via {delivery_method}. Ensure timeline aligns with {desired_due_date}",
                    "priority": 2
                }
            ]
        },
        {
            "order": 2,
            "name": "Design & Mockup Creation",
            "description_template": """Create design concepts and realistic mockups for client review:

**Design Requirements:**
- Item: {merch_item}
- Decoration method: {decoration_method}
- Review any client-provided assets or brand guidelines

**Deliverables:**
1. Create 3 distinct design concepts showing decoration placement
2. Prepare realistic digital mockups on {merch_item}
3. Show designs in context of {decoration_method} application
4. Consider size/color options if applicable

**Quality Standards:**
- Ensure designs are suitable for {decoration_method}
- Follow brand guidelines if provided
- Show realistic representation of final product""",
            "priority": 1,
            "depends_on_order": 1,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Review client assets and brand guidelines",
                    "description": "Review any provided logos, brand colors, fonts, or reference materials",
                    "priority": 1
                },
                {
                    "name": "Create 3 design concepts",
                    "description": "Develop 3 distinct design concepts considering {decoration_method} constraints",
                    "priority": 1
                },
                {
                    "name": "Prepare digital mockups",
                    "description": "Create photorealistic mockups showing designs on {merch_item}",
                    "priority": 1
                }
            ]
        },
        {
            "order": 3,
            "name": "Client Design Approval",
            "description_template": """Present mockups to client and collect feedback:

**Presentation:**
- Send all 3 design concepts with mockups
- Explain decoration method capabilities/limitations
- Request client to select preferred option

**Feedback Collection:**
- Document client's preferred design
- Note any requested changes or adjustments
- Confirm final design direction

**Next Steps:**
Once approved, proceed to sample production. If revisions needed, update design accordingly.""",
            "priority": 1,
            "depends_on_order": 2,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Send mockups for client review",
                    "description": "Deliver all design concepts with clear presentation",
                    "priority": 1
                },
                {
                    "name": "Collect and document feedback",
                    "description": "Gather client feedback, note preferred option and any changes",
                    "priority": 1
                },
                {
                    "name": "Finalize approved design",
                    "description": "Make any minor adjustments and prepare final design files",
                    "priority": 1
                }
            ]
        },
        {
            "order": 4,
            "name": "Order Production Sample",
            "description_template": """Order physical sample for client approval before full production run:

**Sample Details:**
- Item: {merch_item}
- Decoration: {decoration_method}
- Quantity: 1-2 sample units

**Purpose:**
Verify decoration quality, colors, placement, and overall product before committing to {quantity} unit production run.

**Quality Check:**
- Inspect decoration quality ({decoration_method})
- Verify colors match design
- Check placement accuracy
- Assess overall product quality

**Timeline:**
Factor in sample production time before full run to meet {desired_due_date} deadline.""",
            "priority": 2,
            "depends_on_order": 3,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Order sample from supplier",
                    "description": "Place sample order with approved design",
                    "priority": 1
                },
                {
                    "name": "Quality check sample",
                    "description": "Inspect sample for decoration quality, colors, and placement accuracy",
                    "priority": 1
                }
            ]
        },
        {
            "order": 5,
            "name": "Client Sample Approval",
            "description_template": """Send physical sample to client for final approval:

**Sample Review:**
- Ship sample to client for hands-on review
- Client evaluates: decoration quality, colors, placement, product quality
- Client provides go-ahead for full production

**Decision Points:**
- ✅ Approved: Proceed to full production
- ⚠️ Minor adjustments: Make changes and re-sample if needed
- ❌ Major issues: Revise design and repeat sample process

**Documentation:**
Record client's approval or requested changes for production reference.""",
            "priority": 1,
            "depends_on_order": 4,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 6,
            "name": "Production - Full Run",
            "description_template": """Execute full production run of {quantity} units:

**Production Details:**
- Quantity: {quantity} {merch_item}
- Size breakdown: {sizes_breakdown}
- Decoration: {decoration_method}

**Production Steps:**
1. Place production order with supplier
2. Monitor production progress
3. Conduct quality inspection upon completion
4. Verify all quantities and sizes are correct

**Quality Control:**
- Inspect random samples from production run
- Verify decoration consistency
- Check for defects or issues
- Ensure sizing is accurate

**Timeline:**
Coordinate with supplier to meet {desired_due_date} deadline, factoring in shipping time.""",
            "priority": 1,
            "depends_on_order": 5,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Place production order",
                    "description": "Submit production order for {quantity} units with confirmed specifications",
                    "priority": 1
                },
                {
                    "name": "Monitor production progress",
                    "description": "Track production status and address any issues promptly",
                    "priority": 2
                },
                {
                    "name": "Quality inspection",
                    "description": "Conduct thorough quality check of finished products before shipping",
                    "priority": 1
                }
            ]
        },
        {
            "order": 7,
            "name": "Shipping & Delivery",
            "description_template": """Package and ship completed order to client:

**Shipping Details:**
- Recipient: {ship_to_name}
- Address: {ship_to_address}
- Method: {delivery_method}
- Deadline: {desired_due_date}

**Packaging:**
- Properly package {quantity} {merch_item}
- Organize by sizes if applicable
- Include packing slip/invoice

**Delivery Tracking:**
- Arrange shipping via {delivery_method}
- Provide tracking information to client
- Confirm successful delivery

**Final Steps:**
- Notify client of shipment
- Share tracking details
- Follow up to ensure receipt""",
            "priority": 1,
            "depends_on_order": 6,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Package products",
                    "description": "Properly package all {quantity} units organized by size",
                    "priority": 1
                },
                {
                    "name": "Arrange shipping",
                    "description": "Schedule {delivery_method} to {ship_to_address}",
                    "priority": 1
                },
                {
                    "name": "Confirm delivery",
                    "description": "Track shipment and confirm successful delivery to client",
                    "priority": 2
                }
            ]
        }
    ]
}


MERCHANDISE_PROMOTIONAL_TEMPLATE = {
    "work_type": "Promotional Items (Merchandise)",
    "description": "Template for mugs, pens, bags, keychains, and other promotional products",
    "main_tasks": [
        {
            "order": 1,
            "name": "Confirm Project Requirements",
            "description_template": """Verify all project requirements with client:

**Product Details:**
- Item: {merch_item}
- Quantity: {quantity}
- Decoration method: {decoration_method}

**Delivery:**
- Ship to: {ship_to_name}
- Address: {ship_to_address}
- Method: {delivery_method}
- Deadline: {desired_due_date}

Confirm all specifications and document special requirements.""",
            "priority": 1,
            "depends_on_order": None,
            "dependent_status": None,
            "subtasks": [
                {
                    "name": "Verify quantities and item specs",
                    "description": "Confirm {quantity} units of {merch_item} with client",
                    "priority": 1
                },
                {
                    "name": "Confirm decoration method",
                    "description": "Verify {decoration_method} is suitable for {merch_item}",
                    "priority": 1
                },
                {
                    "name": "Select product specifications",
                    "description": "Confirm colors, sizes (if applicable), and any variations",
                    "priority": 2
                }
            ]
        },
        {
            "order": 2,
            "name": "Design Artwork",
            "description_template": """Create artwork for {merch_item}:

**Design Considerations:**
- Decoration method: {decoration_method}
- Item constraints (size, shape, surface)
- Brand guidelines

**Deliverables:**
- Create artwork suitable for {decoration_method}
- Prepare print-ready files
- Show mockup on {merch_item}""",
            "priority": 1,
            "depends_on_order": 1,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Create artwork design",
                    "description": "Design artwork considering {decoration_method} requirements",
                    "priority": 1
                },
                {
                    "name": "Prepare print-ready files",
                    "description": "Export files in required formats for {decoration_method}",
                    "priority": 1
                }
            ]
        },
        {
            "order": 3,
            "name": "Client Artwork Approval",
            "description_template": """Present artwork to client for approval:

- Send mockup showing artwork on {merch_item}
- Collect feedback
- Finalize approved artwork""",
            "priority": 1,
            "depends_on_order": 2,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 4,
            "name": "Order & Review Sample",
            "description_template": """Order production sample for quality verification:

- Item: {merch_item}
- Decoration: {decoration_method}
- Purpose: Verify quality before {quantity} unit production

Check decoration quality, colors, and overall product.""",
            "priority": 2,
            "depends_on_order": 3,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 5,
            "name": "Production",
            "description_template": """Execute production of {quantity} units:

**Production Details:**
- Quantity: {quantity} {merch_item}
- Decoration: {decoration_method}

**Quality Control:**
- Monitor production
- Inspect finished products
- Verify quantities

Coordinate timeline to meet {desired_due_date}.""",
            "priority": 1,
            "depends_on_order": 4,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Place production order",
                    "description": "Submit order for {quantity} units",
                    "priority": 1
                },
                {
                    "name": "Quality check",
                    "description": "Inspect finished products for quality and accuracy",
                    "priority": 1
                }
            ]
        },
        {
            "order": 6,
            "name": "Shipping & Delivery",
            "description_template": """Ship completed order to client:

**Shipping:**
- To: {ship_to_name}
- Address: {ship_to_address}
- Method: {delivery_method}

Package {quantity} units and arrange delivery.""",
            "priority": 1,
            "depends_on_order": 5,
            "dependent_status": "completed",
            "subtasks": []
        }
    ]
}


MERCHANDISE_SIGNAGE_TEMPLATE = {
    "work_type": "Signage (Merchandise)",
    "description": "Template for signage projects",
    "main_tasks": [
        {
            "order": 1,
            "name": "Confirm Project Requirements",
            "description_template": """Verify signage specifications:

**Signage Details:**
- Type: {merch_item}
- Quantity: {quantity}
- Materials and dimensions

**Installation:**
- Location requirements
- Installation method
- Timeline: {desired_due_date}""",
            "priority": 1,
            "depends_on_order": None,
            "dependent_status": None,
            "subtasks": [
                {
                    "name": "Verify dimensions and materials",
                    "description": "Confirm size specifications and material selection",
                    "priority": 1
                },
                {
                    "name": "Check installation requirements",
                    "description": "Assess site conditions and installation method",
                    "priority": 1
                }
            ]
        },
        {
            "order": 2,
            "name": "Design Signage",
            "description_template": """Create signage design:

- Design graphics for {merch_item}
- Prepare technical specifications
- Create visual mockups""",
            "priority": 1,
            "depends_on_order": 1,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Create design concepts",
                    "description": "Develop signage design with branding elements",
                    "priority": 1
                },
                {
                    "name": "Prepare technical specifications",
                    "description": "Document dimensions, materials, and production specs",
                    "priority": 1
                }
            ]
        },
        {
            "order": 3,
            "name": "Client Approval",
            "description_template": """Present signage design for client approval:

- Send mockups and specifications
- Collect feedback
- Finalize design""",
            "priority": 1,
            "depends_on_order": 2,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 4,
            "name": "Production",
            "description_template": """Fabricate signage:

- Quantity: {quantity}
- Materials as specified
- Quality inspection""",
            "priority": 1,
            "depends_on_order": 3,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Fabrication",
                    "description": "Produce signage according to specifications",
                    "priority": 1
                },
                {
                    "name": "Quality inspection",
                    "description": "Verify quality and accuracy before installation",
                    "priority": 1
                }
            ]
        },
        {
            "order": 5,
            "name": "Installation Coordination",
            "description_template": """Prepare for signage installation:

- Schedule installation date
- Prepare site
- Coordinate logistics""",
            "priority": 1,
            "depends_on_order": 4,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Schedule installation",
                    "description": "Coordinate installation date with client and installers",
                    "priority": 1
                },
                {
                    "name": "Prepare site",
                    "description": "Ensure installation location is ready",
                    "priority": 2
                }
            ]
        },
        {
            "order": 6,
            "name": "Installation & Final Review",
            "description_template": """Install signage and conduct final review:

- Professional installation
- Client walkthrough
- Final approval""",
            "priority": 1,
            "depends_on_order": 5,
            "dependent_status": "completed",
            "subtasks": []
        }
    ]
}


MERCHANDISE_PACKAGING_TEMPLATE = {
    "work_type": "Packaging (Merchandise)",
    "description": "Template for custom packaging projects",
    "main_tasks": [
        {
            "order": 1,
            "name": "Packaging Requirements",
            "description_template": """Define packaging specifications:

**Package Details:**
- Type: {merch_item}
- Quantity: {quantity}
- Dimensions and materials

**Purpose:**
- Product protection
- Branding elements
- Special features""",
            "priority": 1,
            "depends_on_order": None,
            "dependent_status": None,
            "subtasks": [
                {
                    "name": "Define dimensions and materials",
                    "description": "Specify package size, structure, and material type",
                    "priority": 1
                },
                {
                    "name": "Confirm quantities and variations",
                    "description": "Verify {quantity} units and any size/style variations",
                    "priority": 1
                }
            ]
        },
        {
            "order": 2,
            "name": "Structural Design",
            "description_template": """Create packaging structure:

- Design die-line
- Plan structural elements
- Consider functionality""",
            "priority": 1,
            "depends_on_order": 1,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Create die-line",
                    "description": "Design cutting template for packaging structure",
                    "priority": 1
                },
                {
                    "name": "Design structure",
                    "description": "Plan folds, closures, and assembly",
                    "priority": 1
                }
            ]
        },
        {
            "order": 3,
            "name": "Graphic Design",
            "description_template": """Design packaging graphics:

- Create visual design
- Apply branding
- Prepare mockups""",
            "priority": 1,
            "depends_on_order": 2,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Design packaging graphics",
                    "description": "Create visual design with branding elements",
                    "priority": 1
                },
                {
                    "name": "Create mockups",
                    "description": "Prepare realistic 3D mockups for client review",
                    "priority": 1
                }
            ]
        },
        {
            "order": 4,
            "name": "Client Approval",
            "description_template": """Present packaging design for approval:

- Send mockups and specifications
- Collect feedback
- Finalize design""",
            "priority": 1,
            "depends_on_order": 3,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 5,
            "name": "Prepare Production Files",
            "description_template": """Prepare files for production:

- Create print-ready artwork
- Prepare die-line files
- Document specifications""",
            "priority": 1,
            "depends_on_order": 4,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Create print-ready files",
                    "description": "Export artwork in production-ready formats",
                    "priority": 1
                },
                {
                    "name": "Prepare specifications",
                    "description": "Document all production requirements",
                    "priority": 1
                }
            ]
        },
        {
            "order": 6,
            "name": "Production",
            "description_template": """Execute packaging production:

- Quantity: {quantity}
- Review prototype
- Full production run""",
            "priority": 1,
            "depends_on_order": 5,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Prototype review",
                    "description": "Review physical prototype before full production",
                    "priority": 1
                },
                {
                    "name": "Full production run",
                    "description": "Produce {quantity} units with quality control",
                    "priority": 1
                }
            ]
        },
        {
            "order": 7,
            "name": "Delivery",
            "description_template": """Deliver completed packaging:

- Ship to: {ship_to_address}
- Method: {delivery_method}
- Confirm receipt""",
            "priority": 1,
            "depends_on_order": 6,
            "dependent_status": "completed",
            "subtasks": []
        }
    ]
}
