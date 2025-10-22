# from PIL import Image


# def generate_description(file_path):
#     from transformers import BlipProcessor, BlipForConditionalGeneration

#     processor = BlipProcessor.from_pretrained("Salesforce/blip-image-captioning-base")
#     model = BlipForConditionalGeneration.from_pretrained(
#         "Salesforce/blip-image-captioning-base"
#     )
#     raw_image = Image.open(file_path).convert("RGB")

#     inputs = processor(raw_image, return_tensors="pt")

#     # Generate the caption
#     out = model.generate(**inputs)

#     # Decode and print the caption
#     caption = processor.decode(out[0], skip_special_tokens=True)
#     text_prompt = "colors are"
#     inputs_conditional = processor(raw_image, text=text_prompt, return_tensors="pt")
#     out_conditional = model.generate(**inputs_conditional)
#     caption_conditional = processor.decode(out_conditional[0], skip_special_tokens=True)
#     return f"{caption} and {caption_conditional}"
